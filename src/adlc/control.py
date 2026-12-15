"""The `./adlc` command: every lifecycle transition, as one command.

A stage run used to be bookkeeping the agent typed out: read the state file,
work out which transition applies, edit YAML by hand, then remember to
regenerate the timeline. Measured across 40 stage runs, that was 41 percent of
the tool calls and 21 percent of the context tokens, and it separated the three
acts that must happen together — validate, write, regenerate.

Each command here applies one transition of the run protocol, reaches the
single validation boundary in `state.py::save`, and regenerates that feature's
timeline in the same process. A refusal happens before the write, so an
invalid record never reaches disk and never reaches a rendered timeline.

What this module does *not* decide is the stage's work. The agent still scopes,
reviews, decides findings, plans, implements, and writes the prose; the command records
what happened.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from copy import deepcopy
from dataclasses import asdict, replace
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import yaml

from adlc import (
    SESSION_ID,
    SESSION_VARIABLES,
    acceptance,
    delivery_hold,
    documents,
    events,
    execution,
    hook_pre_tool_use,
    kpi,
    lifecycle,
    linear,
    observations,
    operator_record,
    orca_cli,
    policy,
    quota,
    runtime_identity,
    spending,
    stage_selection,
    state,
    stops,
    timeline,
    workflow_rules,
    workspace,
)
from adlc import (
    config as adlc_config,
)
from adlc.state import StateError, Workspace

if TYPE_CHECKING:
    from adlc import brief, coordination

#: Every stage completes through `finish`. A review's finding ids are read out
#: of its review report rather than typed here, because the ids are permanent links
#: and a later reader cannot tell a guessed one from a read one.
COMPLETABLE_STAGES: frozenset[str] = frozenset(workflow_rules.STAGE_IDS) - {"resolve"}

#: The stages whose entry lists the plan phases it covered.
PHASED_STAGES: frozenset[str] = frozenset(
    {"implement", "code-review", "code-security-review"}
)

#: The stage ids a command accepts, plus the derivation word.
STAGE_ARGUMENTS: tuple[str, ...] = (*workflow_rules.STAGE_IDS, "next")

#: The commands that load and save the whole record hold the coordination lock
#: from the load to the save. `state.save` locks only the write, so a writer
#: that loaded before another command saved would write its older snapshot
#: over that save and erase it, such as a paid run `spend start` recorded.
#: `commit` takes the lock inside `commit.run` and releases it before `git commit`.
LOCKED_COMMANDS: frozenset[str] = frozenset(
    {
        "begin",
        "question",
        "wait",
        "finish",
        "resolve-pass",
        "present",
        "approve",
        "confirm",
        "phase",
        "spend",
        "decide",
        "amend",
        "stops",
        "runners",
        "complexity",
        "link",
        "observe",
        "workflow",
        "design-decision",
        "hold",
        "risk",
        "pause",
        "operator-hold",
    }
)

#: The question of the two decisions that hold and release a feature. The
#: latest decision with this question states whether the hold is active, so the
#: record needs no field that could contradict its decisions.
OPERATOR_HOLD_QUESTION = "operator hold"
#: The agents that record the operator's hold or release.
OPERATOR_HOLD_PARTIES: tuple[str, ...] = ("author", "coordinator")
_RECORDED_BY = "; recorded by the "


# --- transitions ---------------------------------------------------------------


def _refuse_retired_note_label(note: str, argument: str) -> None:
    labels = lifecycle.retired_stage_ids(note)
    if labels:
        raise StateError(
            f"{argument} contains retired stage label {labels[0]!r}; "
            "saved notes must use descriptive trial names or current stage names",
            f"replace the label in {argument} and repeat the same command",
        )


def freeze_inventory(ws: Workspace) -> int:
    """Freeze the reviewed plan phases as required completion obligations."""
    plan = str((ws.state.get("documents") or {}).get("plan") or "")
    if not plan:
        raise StateError(
            "the phase inventory cannot be frozen because the record declares no plan",
            "complete the plan stage and declare documents.plan first",
        )
    problems = documents.plan_problems(ws.root, plan, freeze=True)
    if problems:
        raise StateError(
            "the phase inventory cannot be frozen:\n  " + "\n  ".join(problems),
            f"correct {plan} before starting implementation",
        )
    text = (ws.root / plan).read_text(encoding="utf-8")
    phases = documents.read_phases(text)
    estimates = documents.phase_estimates(text)
    if not phases:
        raise StateError(
            f"the phase inventory cannot be frozen because {plan} states no phase",
            "add at least one plan phase heading before starting this stage",
        )
    ws.state["phases"] = [
        {"id": phase, "status": "required", "estimate_minutes": estimates[phase]}
        for phase in phases
    ]
    return len(phases)


def reconcile_test_waits(ws: Workspace, instant: str) -> None:
    """A recorded wait belongs to one verifier, even across a Lead restart."""
    from adlc import worker_observation

    waits = [r for r in ws.state.get("execution", [])
             if r.get("kind") == "system-wait" and not r.get("ended") and r.get("queue")]
    if not waits:
        return
    processes = worker_observation._processes()
    for wait in waits:
        owner = wait["queue"]
        observed = processes.get(owner["pid"]) if processes is not None else None
        if processes is None or (
            observed
            and worker_observation.start_matches(owner["process_start"], observed[1])
            is not False
        ):
            raise StateError(
                "The verifier still owns its wait or its exit cannot be proved.",
                f"Wait for verification process {owner['pid']} to exit, then repeat this command.",
                requirement="one-writer",
            )
    for wait in waits:
        wait["ended"] = instant


def abandon_interrupted_run(ws: Workspace) -> list[str]:
    """Abandon unfinished work without ending a human wait or claiming an end.

    The run's phase rows go too when no completion followed them: the next run
    of the same phase writes the one row that the completion check counts
    (`coordination._implementation_entries`), and an earlier row of that phase
    made the check refuse the completion commit.
    """
    run = lifecycle.open_run(ws.state)
    if run is None:
        return []
    reconcile_test_waits(ws, state.now())
    run["kind"] = "abandoned"
    rows = ws.state.setdefault("execution", [])
    completions = [
        (int(entry.get("seq") or 0), phase)
        for entry in ws.state.get("history") or []
        if entry.get("stage") == "implement" and entry.get("verdict") == "done"
        for phase in entry.get("phases") or []
    ]

    def unfinished(row: dict[str, Any]) -> bool:
        if row.get("kind") in ("system-wait", "pause"):
            return row.get("ended") is None
        if row.get("kind") != "phase":
            return False
        if row.get("ended") is None:
            return True
        seq = int(row.get("seq") or 0)
        return seq > int(run.get("seq") or 0) and not any(
            done > seq and phase == row.get("phase") for done, phase in completions
        )

    rows[:] = [row for row in rows if not unfinished(row)]
    return [
        f"abandoned the interrupted {run.get('stage')} run and dropped its "
        "open system-wait row and the phase rows that no completion followed"
    ]


def start(
    ws: Workspace,
    stage: str,
    tool: str,
    instant: str,
    phases: tuple[str, ...] = (),
    reviews: tuple[str, ...] = (),
    *,
    writer: coordination.Assignment | None = None,
    repair: bool = False,
    identity: runtime_identity.RuntimeIdentity | None = None,
) -> list[str]:
    """Apply `p1-start`: close the wait, resume or abandon, open the run.

    `phases` is the resolved target of a phased stage, persisted on the run row
    so the completion claims against what the run set out to do rather than
    against a target recomputed after the record changed under it.

    Returns one line per transition applied, in the order they were applied.
    """
    from adlc import coordination

    identity = identity or runtime_identity.resolve(ws.root, tool).identity
    recovered = coordination.recovery_start(
        ws,
        stage,
        tool,
        instant,
        phases,
        reviews,
        writer,
        repair=repair,
        identity=identity,
    )
    if recovered is not None:
        return recovered
    rows = ws.state.setdefault("execution", [])
    applied: list[str] = []

    closed_wait = False
    for row in rows:
        if row.get("kind") == "human-wait" and row.get("ended") is None:
            row["ended"] = instant
            closed_wait = True
            applied.append(f"closed the open {row.get('reason')} wait")

    run = lifecycle.open_run(ws.state)
    if run is not None:
        from adlc import lead

        if lead.enabled(ws.state):
            lead.require_writer(ws)
            if run.get("stage") == stage and tuple(run.get("phases") or ()) == phases:
                return [f"the {stage} run continues under the current Lead"]
            raise StateError(
                "the Lead's existing run must finish before another run starts",
                f"run `./adlc lead resume {ws.slug}` and continue its saved run",
            )
        pause = _open_row(rows, "pause")
        if run.get("stage") == stage and (closed_wait or pause is not None):
            if pause is not None:
                pause["ended"] = instant
                applied.append("closed the pause")
            applied.append(f"the {stage} run continues")
            return applied
        applied += abandon_interrupted_run(ws)

    rows.append(
        {
            "seq": state.next_seq(ws.state),
            "kind": "run",
            "started": instant,
            "ended": None,
            "stage": stage,
            "tool": tool,
            "model": identity.model,
            "provider": identity.provider,
            "effort": identity.effort,
            **({"repair": True} if repair else {}),
            **({"phases": list(phases)} if phases and not repair else {}),
            **({"reviews": list(reviews)} if stage == "resolve" and reviews else {}),
        }
    )
    applied.append(
        f"opened the {stage} repair run" if repair else f"opened the {stage} run"
    )
    return applied


def finish(
    ws: Workspace,
    instant: str,
    *,
    tool: str,
    model: str,
    provider: str,
    effort: str,
    verdict: str,
    notes: str,
    risk: str = "",
    declared: dict[str, str] | None = None,
    phases: tuple[str, ...] = (),
    review: str = "",
    boundary: str = "",
    operator_words: str = "",
    end_trial: bool = False,
    acknowledge_untried: bool = False,
    acknowledge_defects: bool = False,
    writer: coordination.Assignment | None = None,
    imported_review: dict[str, Any] | None = None,
) -> list[str]:
    """Apply `p3-finish`: write the entry, delete the run row, open the approval
    wait when the workflow holds.

    The entry's `started` comes from the run row, which is the only record of
    when the run began; the row is deleted because the entry now carries both
    instants.
    """
    from adlc import collector, coordination, lead, verify

    coordination.require_replacement_run(ws, writer)
    rows = ws.state.setdefault("execution", [])
    run = lifecycle.open_run(ws.state)
    if run is None:
        raise StateError(
            "no run is open: `begin` opens the run this completion closes, and "
            "a completion without one cannot state when the stage started",
            f"open the run with `./adlc begin next {ws.slug} --tool <tool>`",
        )
    reconcile_test_waits(ws, instant)
    unended = spending.unended(ws.state)
    if unended:
        raise StateError(
            f"paid runs {', '.join(unended)} of this stage run have no recorded "
            "end, so the record does not state their spend",
            f"run `./adlc spend end {ws.slug} {unended[0]}` with --units, --calls, "
            "and --usd as the tool reported them, omitting a meter whose spend is "
            "not known, for each run above; then run this command again",
        )
    stage = str(run.get("stage"))
    if lead.enabled(ws.state) and stage in workflow_rules.CRITIC_STAGES and not lead._accepting.get():
        raise StateError("a Lead imports a critic only through its bound child result", f"run `./adlc child accept {ws.slug} <request-id>`")
    if stage not in COMPLETABLE_STAGES:
        raise StateError(
            f"{stage!r} completes with `resolve-pass`, not `finish`: a resolve "
            "cycle's record is a pass nested under the review it served",
            f"run `./adlc resolve-pass {ws.slug} --reviews <paths> --outcome "
            "<outcome> --summary <one line>`",
        )
    previous_risk = ws.state.get("risk")
    if risk:
        if risk not in lifecycle.RISKS:
            raise StateError(
                f"risk {risk!r} is not one of {lifecycle.RISKS}",
                f"pass --risk with one of {lifecycle.RISKS}",
            )
        ws.state["risk"] = risk
    if stage == "specification" and ws.state.get("risk") not in lifecycle.RISKS:
        raise StateError(
            "scope classifies the security risk before it completes "
            "(the `security-classification` rule): pass --risk low|medium|high",
            "run the same `./adlc finish` again with --risk low, medium, or high",
        )
    if stage == "specification" or risk:
        problems = stops.workflow_problems(ws.state)
        if problems:
            raise StateError(
                "; ".join(problems),
                f"select another route with `./adlc workflow {ws.slug} --route <entry>` "
                "or correct the risk classification before retrying",
            )
    if stage == workflow_rules.ACCEPT and verdict not in workflow_rules.ACCEPT_VERDICTS:
        raise StateError(
            f"the operator's review ends {workflow_rules.ACCEPT_VERDICTS[0]!r} or "
            f"{workflow_rules.ACCEPT_VERDICTS[1]!r}, not {verdict!r}",
            "run the same command with --verdict accepted, or --verdict defects "
            "when accept.md files the operator's findings",
            "acceptance",
        )
    linear.refuse_secret_shaped(notes, "--notes")
    _refuse_retired_note_label(notes, "--notes")
    linear.refuse_secret_shaped(verdict, "--verdict")
    linear.refuse_secret_shaped(boundary, "--boundary")
    linear.refuse_secret_shaped(operator_words, "--operator-words")
    accepted = (
        stage == workflow_rules.ACCEPT and verdict == workflow_rules.ACCEPT_VERDICTS[0]
    )
    if (
        operator_words or end_trial or acknowledge_untried or acknowledge_defects
    ) and stage != workflow_rules.ACCEPT:
        raise StateError(
            "trial end arguments belong to accept only",
            "run the same command without trial end arguments",
        )
    if boundary and stage != "specification":
        raise StateError(
            "--boundary belongs to the specification completion only: it is the "
            "one comment ADLC posts on the Linear issue at that moment",
            "run the same command without --boundary",
        )
    if (
        stage == "specification"
        and verdict != "dropped"
        and ws.state.get("task")
        and not boundary
    ):
        raise StateError(
            "a linked specification states its boundary: it is the one comment "
            "posted on the Linear issue, and the entry carries it",
            "run the same command with --boundary '<one sentence: what is in, "
            "and the main exclusion>'",
        )
    is_repair = stage == "implement" and run.get("repair") is True
    if is_repair:
        if verdict not in ("done", "failed"):
            raise StateError(
                f"a repair implement run finishes with --verdict done or failed, not {verdict!r}",
                f"run `./adlc finish {ws.slug} --verdict done|failed --notes <one line> --tool {tool}`",
            )
        if phases:
            raise StateError(
                "a repair implement run takes no --phases",
                f"run the same `./adlc finish {ws.slug}` command without --phases",
            )
    crossing = lifecycle.crossing_problems(
        ws.state, stage, blocked=verdict in ("blocked", "failed"), repair=is_repair
    )
    if crossing:
        raise StateError(
            "the stage prerequisites are not satisfied:\n  " + "\n  ".join(crossing),
            f"resolve the open review first: `./adlc begin resolve {ws.slug} "
            "--tool <tool>`",
        )
    for key, path in (declared or {}).items():
        # A pinned document a record written before it existed lacks is still
        # one the completion may declare.
        if (
            key not in ws.state.get("documents", {})
            and key not in workspace.PINNED_ARTIFACTS
        ):
            raise StateError(
                f"document {key!r} is not one of "
                f"{sorted(ws.state.get('documents') or {})}",
                "pass --document with one of the keys above",
            )
        ws.state["documents"][key] = path
    if stage == "close" and "retrospective" in (declared or {}):
        path = declared["retrospective"]
        try:
            text = (ws.root / path).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise StateError(
                f"{path} is unreadable: {error}",
                "write the retrospective, then run the completion again",
            ) from error
        if not documents.retrospective_written_sections(text):
            raise StateError(
                f'{path} has no "## Summary" section',
                "write the summary from `.adlc/local/share/adlc/templates/"
                "retrospective.md`, then run the completion again",
            )
        unfiled = documents.retrospective_unfiled_follow_ups(text)
        if unfiled:
            raise StateError(
                f"{path} has follow-up items that name no filed issue:\n  "
                + "\n  ".join(unfiled),
                f"file each with `./adlc task follow-up {ws.slug} …` and write its "
                "key as `issue: <KEY>` in the item, then run the completion again",
            )
    spec_applied, route = (
        _require_feature_spec(ws)
        if stage == "specification" and verdict != "dropped"
        else ([], {})
    )
    plan_reports = _plan_file_reports(ws) if stage == "plan" else []
    claims = _claim_problems(rows, run, stage, phases, verdict=verdict, record=ws.state)
    if claims:
        raise StateError(
            "the completion claims phases this run did not cover:\n  "
            + "\n  ".join(claims),
            (
                "Record the missing intervals before finishing. " + " ".join(
                    f"Run ./adlc phase start {ws.slug} {p} then ./adlc phase end {ws.slug} {p}."
                    for p in phases if p in run.get("phases", []) and not any(
                        r.get("kind") == "phase" and r.get("phase") == p and r.get("ended")
                        and r["seq"] > run["seq"] for r in rows
                    )
                )
                if any("no closed phase row" in problem for problem in claims)
                else "pass --phases with the ids this run targeted and executed"
            ),
        )
    if imported_review is not None and lead.enabled(ws.state) and lead._accepting.get():
        extra = imported_review
        extra_applied = [f"Simplicity: {extra['simplicity']}"]
    else:
        extra, extra_applied = _entry_extras(
            ws, stage, phases, review, verdict=verdict, repair=is_repair
        )
    extra_applied = spec_applied + plan_reports + extra_applied
    if stage == workflow_rules.ACCEPT:
        trial = run.get("trial")
        if not trial:
            raise StateError(
                "this trial has no frozen part inventory",
                f"freeze it with `./adlc wait open {ws.slug} --kind human-wait "
                "--reason acceptance --trial-report <report>`: add --part with the "
                "first pending part, or omit --part when every part is retained",
            )
        current = acceptance.snapshot(ws.root, ws.state, run, extra["review"])
        if (
            current["revision"] != acceptance.comparable_revision(trial, root=ws.root)
            or current["report"] != trial["report"]
        ):
            raise StateError(
                "the trial implementation or evidence changed after presentation",
                "restore the presented evidence and record defects before remediation",
            )
        # A rerun that retains every answer of an explicitly ended trial, and
        # files no finding, keeps that end: asking the operator to end it
        # again would repeat a decision with nothing new in it.
        retained = (
            None
            if end_trial or operator_words or acknowledge_untried or acknowledge_defects
            else acceptance.retained_end(
                ws.state, trial, verdict, extra["findings"], root=ws.root
            )
        )
        extra["trial"] = trial
        if retained is not None:
            extra.update(retained)
            approval_words = next(
                str(d["decision"])
                for d in ws.state["decisions"]
                if d.get("id") == retained["trial_end"]
            )
            extra_applied.append(
                f"kept the explicit operator end {retained['trial_end']} of accept "
                f"entry {retained['trial_end_retained']['entry']}: every part "
                "retains its answer and the report files no finding"
            )
        else:
            checked_answers = acceptance.completion(
                ws.state,
                trial,
                verdict,
                extra["findings"],
                ended=end_trial,
                words=operator_words,
                acknowledge_untried=acknowledge_untried,
                acknowledge_defects=acknowledge_defects,
                root=ws.root,
            )
            if end_trial:
                extra_applied += decide(
                    ws,
                    instant,
                    question="acceptance: explicit operator end and overall result",
                    decision=operator_words,
                    by="user",
                    klass="product",
                )
                end_decision = ws.state["decisions"][-1]
                end_decision["acceptance_end"] = {
                    "revision": trial["revision"],
                    "result": verdict,
                    "acknowledge_untried": acknowledge_untried,
                    "acknowledge_defects": acknowledge_defects,
                }
                extra["trial_end"] = end_decision["id"]
            approval_words = (
                operator_words
                if end_trial
                else "; ".join(
                    f"{answer['acceptance']['part']}: {answer['decision']}"
                    for answer in checked_answers
                )
            )
    if stage == "implement" and verdict == "done":
        # Only `done` satisfies an inventory obligation, so another verdict
        # still records a blocked phase without a test run. A hand-off ends
        # the assignment at this phase, so it owes the derived run: the next
        # session's run never tests the departing session's change.
        assigned = _assigned_phases(ws)
        if (run.get("context_check") or {}).get("decision") == collector.HAND_OFF:
            claimed = [assigned.index(phase) for phase in phases if phase in assigned]
            assigned = assigned[: max(claimed) + 1] if claimed else assigned
        tested = verify.phase_test_problems(ws, run, list(phases), assigned)
        if tested.problems:
            raise StateError(
                "the phase's change has no accepted test run:\n  "
                + "\n  ".join(tested.problems),
                tested.next_command,
            )
        extra_applied += tested.accepted
    from adlc import coordination

    if stage == "close":
        # Cleanup can close a live page before the later record save checks ownership.
        if lead.enabled(ws.state):
            lead.require_writer(ws)
        try:
            cleanup = coordination.browser_command(ws.root, ws.slug, "release", cleanup=True)
        except orca_cli.BrowserError:
            cleanup = {"status": "unconfirmed"}
            events.warn("saved-work-kept", "Retained browser cleanup could not be confirmed.",
                        "Check the retained page when the workspace is available.")
            extra_applied.append("retained browser cleanup remains unconfirmed")
        if cleanup["status"] == "released":
            extra_applied.append(
                "released retained browser reference; page " + cleanup["page"]
            )
    extra_applied += coordination.copy_preconditions(ws, instant)
    extra_applied += operator_record.copy_to(ws)
    started = run["started"]
    rows.remove(run)
    if is_repair:
        from adlc import affected

    entry = {
        "seq": state.next_seq(ws.state),
        "stage": stage,
        **(
            {"repair": True, "tree": affected.tree_hash(ws.root, ws.slug)}
            if is_repair
            else ({"phases": list(phases)} if stage in PHASED_STAGES else {})
        ),
        "started": started,
        "finished": instant,
        "tool": tool,
        "model": model,
        "provider": provider.strip().lower(),
        "effort": effort,
        "base_commit": state.head(ws.root),
        "verdict": verdict,
        "notes": notes,
        **({"boundary": boundary} if boundary else {}),
        **({"context_check": run["context_check"]} if "context_check" in run else {}),
        **extra,
    }
    ws.state.setdefault("history", []).append(entry)
    is_post_close = (
        ws.state.get("status") == "closed"
        and stage in execution.POST_CLOSE_STAGES
        and execution.close_entry(ws.state) is not None
    )
    if not is_repair and not is_post_close:
        ws.state["stage"] = stage
    ws.state["updated"] = instant
    if stage == "specification" and verdict != "dropped":
        extra_applied += _classify_specification(ws, instant)
        extra_applied += _calculate_workflow(
            ws, instant, route,
            high_risk_transition=previous_risk != "high" and ws.state.get("risk") == "high",
        )
    elif previous_risk != "high" and ws.state.get("risk") == "high":
        extra_applied += _repository_workflow(ws, instant)
        if "route" not in stops.fixed_parts(ws.state):
            calculation = stops.effective_answers(ws.state)
            if not stops.route_facts_available(calculation):
                extra_applied.append(
                    "selected route retained: route judgments are unavailable"
                )
            else:
                chosen_route, reason = stops.calculate_route(
                    stops.calculation_facts(calculation, "high")
                )
                extra_applied += _set_part(ws, instant, "route", chosen_route, reason)
        extra_applied += _promote_high_risk_stops(
            ws, instant, high_risk_transition=True
        )
    extra_applied += _collect_usage(
        ws, tool=tool, started=started, ended=instant, ref=f"entry-{entry['seq']}"
    )
    if accepted:
        # The trial asked the operator to approve this code, so their answer
        # is the `code` approval and no second question follows it.
        extra_applied += decide(
            ws,
            instant,
            question=f"approval: approve the code by the {stage} trial",
            decision=f"go — the operator's words: {approval_words.strip()}",
            by="user",
            klass="product",
        )
    applied = [
        f"wrote the {stage} entry and deleted the run row",
        *extra_applied,
    ]

    # The terminal forms close the feature and leave no open row behind; post-close
    # code critics keep `status: closed` and `stage: close`; every other completion
    # marks it active, which is what a reopened feature needs after new work.
    terminal = stage == "close" or (stage == "specification" and verdict == "dropped")
    ws.state["status"] = "closed" if (terminal or is_post_close) else "active"
    if terminal:
        applied.append("closed the feature; no approval is owed")
        if stage == "close":
            dhold = delivery_hold.read(ws.root, ws.slug)
            if dhold is not None:
                applied.append(
                    f"delivery hold: {delivery_hold.format_problem(ws.slug, dhold)}"
                )
    elif is_repair:
        following = workflow_rules.derive_next_stage(ws.state)
        applied.append(
            f"continue: repair recorded; next is {following.text or 'none'}"
        )
    else:
        applied += _completion_wait(
            ws,
            instant,
            completed=stage,
            tool=tool,
            model=model,
            provider=provider,
            effort=effort,
        )
    return applied


def _plan_file_reports(ws: Workspace) -> list[str]:
    """Refuse a pending phase that marks a tracked file new; the type-name reports of
    `documents.plan_file_check` are lines of the completion."""
    plan = str((ws.state.get("documents") or {}).get("plan") or "")
    checked = documents.plan_file_check(
        ws.root, plan, workflow_rules.coverage(ws.state).implemented
    )
    if checked.refused:
        raise StateError(
            "a pending phase marks a tracked file new:\n  "
            + "\n  ".join(checked.refused),
            "in each listed pending phase, list an existing file under `Edited:` "
            "or correct its path, then run the same completion again; "
            "implemented phases retain their original `New:` labels",
        )
    return [f"plan check: {line}" for line in checked.reported]


def _require_feature_spec(
    ws: Workspace,
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """Name the finished feature specification the complexity is read from,
    and read its two route answers.

    A finish that names no `feature_spec` takes the workspace's allocated
    `spec.md`, the path the brief gives the stage; without that file the
    finish is refused before anything is written, because classifying no text
    records `standard` exactly as a chooser failure does, and the operator
    could not tell the two apart. The answer "no" to the product-rule question
    is refused while the record declares a behaviour amendment to an
    authoritative specification, because that amendment is a changed rule of
    the product, and the route would skip the review of the specification.
    """
    declared = ws.state.setdefault("documents", {})
    allocated = str(declared.get("feature_spec") or f"{ws.prefix}/spec.md")
    if not (ws.root / allocated).is_file():
        raise StateError(
            "the specification completes without its document: "
            f"{allocated} does not exist, so "
            "the feature's complexity would be classified from no text",
            f"write {allocated}, or run the same command with --document "
            "feature_spec=<the specification's path>",
        )
    text = (ws.root / allocated).read_text(encoding="utf-8")
    route = stops.route_answers(text)
    amended = stops.product_rule_amendments(ws.state, root=ws.root)
    if amended and not route["product_rule"]["answer"]:
        raise StateError(
            "the specification answers no to `Changes a rule of the product`, "
            f"and the record declares the behaviour amendment {', '.join(amended)} "
            "to an authoritative specification, which changes a rule of the product",
            "answer yes and name the rule in `### Route answers`, or, when the "
            f"amendment only corrects wording, run `./adlc amend edit {ws.slug} "
            "<id> --effect wording`; then repeat completion",
        )
    if not stops.done_when_items(text):
        raise StateError(
            f"the specification {allocated} has no `## Done when` section with a "
            "list item, and the acceptance worker tries each item with no "
            "other list",
            "add at least one `## Done when` bullet or numbered item that the "
            "operator can check, then repeat specification completion",
        )
    applied = []
    if not declared.get("feature_spec"):
        declared["feature_spec"] = allocated
        applied.append(
            f"recorded feature_spec {allocated}, the allocated specification"
        )
    return applied, route


def _specification_and_request_text(ws: Workspace) -> str:
    """Read the finished specification together with the mechanical `request.md`
    snapshot when present so thin delta specs keep full request context for
    complexity and workflow classification."""
    parts: list[str] = []
    req_path = linear.request_path(ws)
    if req_path.is_file():
        try:
            parts.append(req_path.read_text(encoding="utf-8"))
        except OSError:
            pass
    spec_path = str((ws.state.get("documents") or {}).get("feature_spec") or "")
    if spec_path:
        try:
            parts.append((ws.root / spec_path).read_text(encoding="utf-8"))
        except OSError:
            pass
    return "\n\n".join(part for part in parts if part)


def _classify_specification(ws: Workspace, instant: str) -> list[str]:
    """Record the feature's complexity from its finished specification, once.

    The specification ran at the `complex` cell because the value did not
    exist yet; the chooser now reads the finished feature specification, where
    a feature's level shows far more often than in its request. Without a
    conforming proposal the feature records `standard`, the default: `complex`
    is for money, access, stored-data meaning, and destructive operations, and
    falling back to it made every feature `complex`. A value already recorded
    — the operator's correction, or an earlier specification run's — stands.
    """
    from adlc import chooser
    if ws.state.get("complexity"):
        return []
    text = _specification_and_request_text(ws)
    proposal = chooser.propose(
        ws.root, text, excluded=policy.runners_of(ws.state).excluded
    )
    if isinstance(proposal, chooser.Proposal):
        value = proposal.value
        decision = (
            f"{value} — proposed by the chooser ({proposal.source}) from the "
            f"finished specification: {proposal.reason}"
        )
    else:
        value = "standard"
        decision = (
            "standard — the default: no chooser proposed a value from the finished "
            f"specification: {proposal.reason}"
        )
    if proposal.candidate_outcomes:
        decision += "; candidates: " + "; ".join(proposal.candidate_outcomes)
    ws.state["complexity"] = value
    return [
        f"complexity {value}",
        *decide(
            ws,
            instant,
            question=COMPLEXITY_QUESTION,
            decision=decision,
            by="default",
            klass=lifecycle.AGENT_CLASS,
        ),
    ]


def _completion_wait(
    ws: Workspace,
    instant: str,
    *,
    completed: str,
    tool: str,
    model: str,
    provider: str,
    effort: str,
) -> list[str]:
    """What a finished run leaves behind: an owed decision, a switch, or nothing.

    Three outcomes, in this order. The feature's workflow decides the first: a
    completion that ends an object the workflow approves, or reaches one of the
    feature's read points, waits for the operator. When it does not hold, the
    next stage's own model policy still can, because no agent can change the
    model it runs on — so a continuation into a stage this runtime cannot serve
    goes to the driver, which makes that hop itself: inside a driver run, or
    from an Orca terminal where this worker starts it. Elsewhere it stops as a
    `model-switch`, naming what to run instead. Otherwise the command prints
    the next step and opens nothing.
    """
    pending = [
        q
        for q in ws.state.get("open_questions") or []
        if q.get("class") in ("product", "security")
    ]
    settled: list[str] = (
        [
            "the existing mandatory questions must be answered before continuation:",
            *(f"  {q['id']}: {q['question']}" for q in pending),
        ]
        if pending
        else []
    )
    successor = _effective_next_stage(ws).stage
    verdict = _successor_policy(
        ws, successor, tool=tool, model=model, provider=provider, effort=effort
    )
    advice = _switch_lines(ws, successor, tool, verdict)
    if completed == stops.SPECIFICATION:
        values = [f"  {line}" for line in confirmation_lines(ws)]
        if confirmation_owed(ws.state):
            # The confirmation is the stop: it holds every next stage, so an
            # approval or a read point here would ask the operator twice, and
            # the hop after it is printed rather than asked as a second
            # decision. No wait opens: the operator waits only for a shown
            # question, which the question hook records. The entry keeps
            # that the completion asked it (`confirmation_unanswered`).
            ws.state["history"][-1]["confirmation"] = True
            lines = [
                *settled,
                "the confirmation is owed: the complexity and the workflow",
                *values,
                *_confirmation_steps(ws),
            ]
            if advice and _driven_assignment(ws, completed):
                return [*lines, f"driver: after the confirmation, next is {successor}"]
            if advice and orca_cli.in_orca_terminal():
                return lines + _driver_handover(
                    ws, completed, successor, tool=tool, model=model, effort=effort
                )
            if advice:
                return [*lines, "after the confirmation, switch the runtime:", *advice]
            return [*lines, f"after the confirmation: next is {successor or 'none'}"]
        settled.extend(["the values apply with no question:", *values])
    holds = stops.completion_hold(ws.state, completed=completed, successor=successor)
    if holds:
        return [*settled, f"the approval is owed: {holds}", *_approval_lines(ws)]
    if pending:
        return settled
    if advice and _driven_assignment(ws, completed):
        # The driver launched this worker and makes the next hop itself; the
        # one row it removes is this one, which is what the KPI measures.
        return [*settled, f"driver: next is {successor}; the driver launches it"]
    if advice and orca_cli.in_orca_terminal():
        return settled + _driver_handover(
            ws, completed, successor, tool=tool, model=model, effort=effort
        )
    if advice:
        _append_wait(ws, instant, "model-switch")
        return [*settled, "opened the model-switch wait", *advice]
    return [
        *settled,
        f"continue: next is {successor or 'none'}; no workflow hold and no "
        "proved model mismatch",
    ]


def _confirmation_steps(ws: Workspace) -> list[str]:
    """What the specification author does inside the confirmation wait."""
    owed = (
        [
            "the direction check is owed: the stops entry has it and this "
            "specification asked none; ask it in your terminal, record each answer "
            f"with `./adlc decide {ws.slug} --question '{DIRECTION_CHECK_PREFIX} "
            "<the question>' …`, and apply the answers to the specification "
            "before the confirmation",
        ]
        if direction_check_owed(ws.state)
        else []
    )
    return [
        *owed,
        "present the three values in your terminal after `./adlc commit`, with "
        "the native question tool; record each correction with `./adlc "
        "complexity`, `./adlc workflow`, or `./adlc risk`",
        f"record the answer: `./adlc confirm {ws.slug}`, then commit the record "
        f"with `./adlc commit {ws.slug} --message 'confirm({ws.slug}): <the "
        "values>'`; `begin` refuses the next stage until then",
    ]


def _assigned_phases(ws: Workspace) -> list[str]:
    """The phases of the saved driver assignment of an implement stage; none
    when no assignment is open, so the frozen inventory alone decides which
    phase owes the derived test run (`verify.phase_run_owed_at`)."""
    from adlc.coordination import STATE_FILE, DriverState, _is_repair

    assignment = DriverState.load(
        ws.directory / STATE_FILE, ws.slug, str(ws.root)
    ).assignment
    if (
        assignment
        and not assignment.accepted
        and assignment.stage == "implement"
        and not _is_repair(assignment)
    ):
        return list(assignment.phases)
    return []


def _driven_assignment(ws: Workspace, stage: str) -> bool:
    """Agent-first workers have an assignment but no driver environment variable."""
    if os.environ.get(runtime_identity.DRIVER_RUN):
        return True
    from adlc.coordination import STATE_FILE, DriverState

    assignment = DriverState.load(
        ws.directory / STATE_FILE, ws.slug, str(ws.root)
    ).assignment
    return bool(assignment and not assignment.accepted and assignment.stage == stage)


def _driver_handover(
    ws: Workspace,
    completed: str,
    successor: str,
    *,
    tool: str,
    model: str,
    effort: str,
) -> list[str]:
    """Hand the next hop to the driver, and this session to it as the author.

    A hand-run author in an Orca terminal — the specification, which starts
    the feature — records its terminal and session in the driver's state, so
    the first critic's result returns to the session that holds the operator's
    answers instead of a new one.
    """
    from adlc import coordination

    lines: list[str] = []
    lifecycle_flow = stops.flow()
    if completed in lifecycle_flow.authors.values():
        name = lifecycle_flow.object_of(completed)
        path = workspace.workspace_dir(ws.root, ws.slug) / coordination.STATE_FILE
        saved = coordination.DriverState.load(path, ws.slug, str(ws.root.resolve()))
        variable = SESSION_VARIABLES.get(tool, "")
        saved.authors[name] = {
            "terminal": orca_cli.in_orca_terminal(),
            "tool": tool,
            "model": model,
            "effort": effort,
            "session": (
                orca_cli.in_orca_terminal()
                if tool == "antigravity"
                else os.environ.get(variable, "") if variable else ""
            ),
        }
        saved.save(path)
        lines.append(f"recorded this terminal as the {name} author for the coordinator")
    return [
        *lines,
        f"Next → the coordinator runs {successor}: after the commit, start it with "
        f"`./adlc orca coordinator {ws.slug}`",
    ]


def _append_wait(ws: Workspace, instant: str, reason: str) -> None:
    ws.state.setdefault("execution", []).append(
        {
            "seq": state.next_seq(ws.state),
            "kind": "human-wait",
            "started": instant,
            "ended": None,
            "reason": reason,
        }
    )


def _successor_policy(
    ws: Workspace,
    successor: str,
    *,
    tool: str,
    model: str,
    provider: str,
    effort: str,
) -> stage_selection.Verdict | None:
    """The next stage's policy verdict for the runtime that just finished.

    A `resolve` returns to the object's author, whichever runtime finished
    here, so this runtime's verdict decides nothing about it. A terminal
    completion has no successor and needs no verdict.
    """
    from adlc import brief
    if not successor or successor == "resolve" or ws.state.get("execution_mode") == "lead":
        return None
    return brief.evaluate(
        ws.root,
        ws,
        successor,
        tool=tool,
        model=model,
        effort=effort,
        provider=provider,
    )


def _switch_lines(
    ws: Workspace, successor: str, tool: str, verdict: stage_selection.Verdict | None
) -> list[str]:
    """What to run next, when the policy proves this runtime cannot serve it.

    The selector names one harness, model, and effort — the same answer the
    brief and the driver give for this record — and the launch line the
    operator types by hand, because a list of candidates left the choice, and
    the mismatch, to be made again in the next terminal.
    """
    if verdict is None or not verdict.proved_mismatch:
        return []
    lines = [
        f"  the next stage {successor} wants the {verdict.stage_class} class, "
        "and this runtime does not serve it",
    ]
    if verdict.same_provider_as_producer:
        lines.append(
            f"  it would also review its own provider's work "
            f"({', '.join(verdict.producers)})"
        )
    try:
        from adlc import coordination

        table = policy.load(ws.root)
        extra_producers = coordination.delivery_repair_producers(
            ws, table, stage=successor
        )
        selection = stage_selection.select_stage(
            table, ws.state, successor, extra_producers=extra_producers
        )
    except StateError as error:
        lines.append(f"  recommendation unavailable: {error.args[0]}")
        return lines
    if selection is None:
        return lines
    lines.append("  " + selection.line())
    argv = table.launch_argv(selection.tool, selection.model, selection.effort)
    lines += [
        f"  launch: {shlex.join(argv)}",
        f"  then run `./adlc begin next {ws.slug} --tool {selection.tool}` there",
    ]
    return lines


def _claim_problems(
    rows: list[Any],
    run: dict[str, Any],
    stage: str,
    phases: tuple[str, ...],
    *,
    verdict: str = "",
    record: dict[str, Any] | None = None,
) -> list[str]:
    """Why the claimed phases exceed what the run targeted and executed.

    A run row with no `phases` key made no persisted claim, which only a record
    without an inventory can open, and keeps the completion's own checks. The
    executed check reads the record's monotonic `seq`, never an instant: instants
    resolve to whole seconds, so two runs can share a `started` value and a
    timestamp comparison cannot prove a phase row belongs to this run.
    """
    if "phases" not in run:
        return []
    targeted = [str(phase) for phase in run.get("phases") or []]
    problems: list[str] = []
    untargeted = [phase for phase in phases if phase not in targeted]
    if untargeted:
        problems.append(
            f"phases {untargeted} were not this run's target {targeted}: "
            "a run claims only what it set out to cover"
        )
    if stage == "implement":
        run_seq = run.get("seq")
        executed = {
            str(row.get("phase"))
            for row in rows
            if isinstance(row, dict)
            and row.get("kind") == "phase"
            and row.get("ended") is not None
            and type(row.get("seq")) is int
            and type(run_seq) is int
            and row["seq"] > run_seq
        }
        unexecuted = [
            phase for phase in phases if phase in targeted and phase not in executed
        ]
        if verdict in ("blocked", "failed") and (len(phases) > 1 or (
            record is not None and phases and (
                verdict == "failed" or documents.phase_answer(record, phases[0])[1] == "block"
            )
        )):
            started = {row.get("phase") for row in rows if row.get("kind") == "phase"
                       and int(row.get("seq") or 0) > int(run_seq or 0)}
            unexecuted = [phase for phase in unexecuted if phase in started]
        if unexecuted:
            problems.append(
                f"phases {unexecuted} have no closed phase row inside this run: "
                "a claimed phase was opened with `phase start` and closed with "
                "`phase end`"
            )
    elif set(phases) != set(targeted):
        missing = [phase for phase in targeted if phase not in phases]
        if missing:
            problems.append(
                f"phases {missing} were this run's target but are not claimed: "
                "a review claims exactly the phases it was opened for"
            )
    return problems


def _entry_extras(
    ws: Workspace,
    stage: str,
    phases: tuple[str, ...],
    review: str,
    *,
    verdict: str = "",
    repair: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    """The keys a review entry adds, with the findings read from its report."""
    from adlc import verify

    if stage in PHASED_STAGES and not repair and not phases and not (
        ws.state.get("execution_mode") == "lead" and not lifecycle.has_inventory(ws.state)
    ):
        raise StateError(
            f"a {stage} entry lists the plan phases it covered: pass --phases",
            "run the same command again with --phases <the ids this run covered>",
        )
    if stage not in workflow_rules.REVIEW_STAGES:
        return {}, []
    path = review or documents.review_path(
        ws.state,
        ws.slug,
        stage,
        phases,
        workspace_prefix=ws.prefix,
    )
    # The operator's own review tries the feature; the simplicity criteria
    # belong to the critics, so its report states no simplicity result.
    critic = stage in workflow_rules.CRITIC_STAGES
    problems = documents.review_problems(
        ws.root, path, documents.previous_findings(ws.state), simplicity=critic
    )
    if critic and (ws.root / path).is_file():
        problems += documents.review_closure_problems(
            ws.root, path, ws.state, stage, phases, verdict
        )
    if (ws.root / path).is_file():
        text = (ws.root / path).read_text(encoding="utf-8")
        problems += [
            f"{path}: {problem}"
            for problem in documents.request_check_problems(
                text, documents.read_findings(text), stage, verdict
            )
        ]
    run = lifecycle.open_run(ws.state)
    if run is not None:
        problems += verify.missing_evidence_citation_problems(
            ws, path, stage, str(run["started"]), state.now()
        )
    if problems:
        raise StateError(
            "the review report cannot be recorded:\n  " + "\n  ".join(problems),
            f"correct {path} and run the same completion again",
        )
    text = (ws.root / path).read_text(encoding="utf-8")
    findings = documents.read_findings(text)
    found = [finding.id for finding in findings]
    read = f"read {len(found)} finding id(s) from {path}: {found or 'none'}"
    if not critic:
        return {"review": path, "findings": found}, [read]
    result = documents.derived_simplicity(text, findings)
    named = documents.simplicity_named(text, findings)
    return (
        {
            "review": path,
            "findings": found,
            "simplicity": result,
            "closure_findings": documents.closure_findings(text),
        },
        [read, f"Simplicity: {result}" + (f" — {', '.join(named)}" if named else "")],
    )


def _wrong_requirements(
    ws: Workspace, reviews: tuple[str, ...], known: dict[str, dict[str, Any]]
) -> list[str]:
    """The undecided findings of the covered reviews that state
    `Scope revision: wrong-requirement`, read from their original reports."""
    found: list[str] = []
    for path in reviews:
        undecided = workflow_rules.unresolved_findings(known[path])
        found += [
            finding.id
            for finding in documents.review_findings(ws.root, ws.state, known[path])
            if finding.id in undecided and finding.revision == "wrong-requirement"
        ]
    return found


def _operator_confirmed(
    ws: Workspace,
    reviews: tuple[str, ...],
    known: dict[str, dict[str, Any]],
    started: str,
) -> list[str]:
    """The findings that waited for the operator's answer when the run started
    and have a `user` decision recorded in this run.

    The operator's own answer to a finding's question is the confirmation that
    a changed requirement needs, as a `Scope revision: wrong-requirement`
    report states it for a finding the reviewer found.
    """
    as_of = (state.next_seq(ws.state), started)
    return [
        finding
        for path in reviews
        for finding, owner in workflow_rules.standing_stops(
            ws.state, known[path], as_of
        ).items()
        if owner.startswith("Q")
        and any(
            workflow_rules.decides_finding(d, path, finding)
            and d.get("decided_by") == "user"
            and str(d.get("at") or "") >= started
            for d in ws.state.get("decisions") or []
        )
    ]


def resolve_pass(
    ws: Workspace,
    instant: str,
    *,
    reviews: tuple[str, ...],
    outcome: str,
    summary: str,
    tool: str,
    model: str,
    provider: str,
    effort: str,
    phases_added: tuple[str, ...] = (),
    remaining: tuple[str, ...] = (),
    blocked: tuple[tuple[str, str], ...] = (),
    operator_question: tuple[tuple[str, str], ...] = (),
    writer: coordination.Assignment | None = None,
) -> list[str]:
    """Append one resolve pass under every review the cycle covered.

    The copies share one `seq` because they record one event; the validator
    already refuses copies that differ, so a cycle cannot say two things about
    itself.
    """
    from adlc import affected, coordination, verify

    coordination.require_replacement_run(ws, writer)
    rows = ws.state.setdefault("execution", [])
    run = lifecycle.open_run(ws.state)
    if run is None or run.get("stage") != "resolve":
        raise StateError(
            "no resolve run is open: `begin resolve` opens the cycle this pass closes",
            f"open it with `./adlc begin resolve {ws.slug} --tool <tool>`",
        )
    reconcile_test_waits(ws, instant)
    unended = spending.unended(ws.state)
    if unended:
        raise StateError(
            f"paid runs {', '.join(unended)} of this stage run have no recorded "
            "end, so the record does not state their spend",
            f"run `./adlc spend end {ws.slug} {unended[0]}` with --units, --calls, "
            "and --usd as the tool reported them, omitting a meter whose spend is "
            "not known, for each run above; then run this command again",
        )
    if outcome not in workflow_rules.OUTCOMES:
        raise StateError(
            f"outcome {outcome!r} is not one of {workflow_rules.OUTCOMES}",
            f"pass --outcome with one of {workflow_rules.OUTCOMES}",
        )
    if not reviews:
        raise StateError(
            "a resolve pass names the reviews it covered: with none, the cycle "
            "would leave no record under any review and its run would vanish",
            "run the same command again with --reviews <the review report paths this "
            "cycle covered>",
        )
    if len(set(reviews)) != len(reviews):
        raise StateError(
            f"a review is named twice in {list(reviews)}",
            "pass --reviews with each review report path once",
        )
    known = {
        str(entry["review"]): entry
        for entry in ws.state.get("history") or []
        if isinstance(entry, dict)
        and entry.get("stage") in workflow_rules.REVIEW_STAGES
        and entry.get("review")
    }
    missing = [path for path in reviews if path not in known]
    if missing:
        raise StateError(
            f"{missing} are not reviews in this history: {sorted(known)}",
            "pass --reviews with the paths listed above",
        )
    if outcome != "record":
        closed = [path for path in reviews if not workflow_rules.is_open(known[path])]
        if closed:
            raise StateError(
                f"{closed} are not open: a pass that changes finding decisions covers "
                "a review with undecided findings; use --outcome record "
                "for a documentation-only pass",
                "run the same command again with --outcome record",
            )
        problems: list[str] = []
        workflow = stops.effective(ws.state)
        for path in reviews:
            problems += documents.resolution_problems(
                ws.root,
                path,
                workflow_rules.unresolved_findings(known[path]),
                workflow,
                record=ws.state,
                review_stage=str(known[path].get("stage") or ""),
            )
        if problems:
            raise StateError(
                "the resolved review cannot be recorded:\n  " + "\n  ".join(problems),
                "correct each review report above and run the same pass again",
            )
    if (
        outcome == "respecify"
        and not _wrong_requirements(ws, reviews, known)
        and not _operator_confirmed(ws, reviews, known, run["started"])
    ):
        raise StateError(
            "a respecify pass returns the feature to its specification, and no "
            "finding of the covered reviews states `Scope revision: "
            "wrong-requirement` or has the operator's own answer to its open "
            "question in this run: only the operator's confirmation changes the "
            "approved scope",
            "record the pass with all-closed, revised, or partial",
        )

    _check_remaining_and_stops(
        ws,
        [known[path] for path in reviews],
        outcome=outcome,
        remaining=remaining,
        blocked=blocked,
        operator_question=operator_question,
        started=run["started"],
    )

    evidence = []
    if outcome in ("all-closed", "revised"):
        evidence = verify.require_resolved_test_evidence(ws, reviews)

    added_to_inventory: list[str] = []
    if phases_added and lifecycle.has_inventory(ws.state):
        inventory = ws.state["phases"]
        known_phases = {
            str(item.get("id")) for item in inventory if isinstance(item, dict)
        }
        repeated = [phase for phase in phases_added if phase in known_phases]
        if len(set(phases_added)) != len(phases_added):
            repeated.extend(
                phase for phase in phases_added if phases_added.count(phase) > 1
            )
        if repeated:
            raise StateError(
                f"phases_added repeats frozen phases {sorted(set(repeated))}",
                "pass only new plan phase ids in --phases-added",
            )
        added_to_inventory = list(phases_added)
        plan = str((ws.state.get("documents") or {}).get("plan") or "")
        try:
            estimates = documents.phase_estimates(
                (ws.root / plan).read_text(encoding="utf-8") if plan else ""
            )
        except OSError:
            estimates = {}
        inventory.extend(
            {
                "id": phase,
                "status": "required",
                **(
                    {"estimate_minutes": estimates[phase]}
                    if estimates.get(phase)
                    else {}
                ),
            }
            for phase in phases_added
        )
        inventory.sort(key=lambda item: execution.phase_key(str(item.get("id"))))

    from adlc import coordination

    copied = coordination.copy_preconditions(ws, instant) + operator_record.copy_to(ws)
    started = run["started"]
    rows.remove(run)
    shared = {
        "seq": state.next_seq(ws.state),
        "started": started,
        "finished": instant,
        "tool": tool,
        "model": model,
        "provider": provider.strip().lower(),
        "effort": effort,
        "base_commit": state.head(ws.root),
        "tree": affected.tree_hash(ws.root, ws.slug),
        "outcome": outcome,
        "summary": summary,
        **({"phases_added": list(phases_added)} if phases_added else {}),
        **({"remaining": list(remaining)} if remaining else {}),
        **({"blocked": dict(blocked)} if blocked else {}),
        **({"operator_question": dict(operator_question)} if operator_question else {}),
    }
    for path in reviews:
        known[path].setdefault("resolution", []).append(dict(shared))
    if outcome == "respecify" and ws.state.get("status") == "closed":
        ws.state["status"] = "active"
        non_repair = [
            e
            for e in ws.state.get("history") or []
            if isinstance(e, dict)
            and not (e.get("stage") == "implement" and e.get("repair") is True)
        ]
        if non_repair:
            ws.state["stage"] = str(non_repair[-1].get("stage") or ws.state["stage"])
    ws.state["updated"] = instant
    applied = [*evidence, f"wrote one {outcome} pass under {list(reviews)}", *copied]
    applied += _collect_usage(
        ws,
        tool=tool,
        started=started,
        ended=instant,
        ref=f"pass-{shared['seq']}",
        start=writer.start_fact("resolve") if writer else None,
    )
    if added_to_inventory:
        applied.append(
            f"appended required phases {added_to_inventory} to the frozen inventory"
        )
    applied += _completion_wait(
        ws,
        instant,
        completed="resolve",
        tool=tool,
        model=model,
        provider=provider,
        effort=effort,
    )
    return applied


def _check_remaining_and_stops(
    ws: Workspace,
    covered: list[dict[str, Any]],
    *,
    outcome: str,
    remaining: tuple[str, ...],
    blocked: tuple[tuple[str, str], ...],
    operator_question: tuple[tuple[str, str], ...],
    started: str,
) -> None:
    """Refuse a pass whose `--remaining`, `--blocked`, or `--operator-question`
    the record cannot back.

    A disposition run (`workflow_rules.disposition`, read as the record stands when
    the run started) is refused until each stopped finding has a decision
    recorded in the run, and while it leaves a stopped finding remaining
    without the operator's own decision: either pass would leave the same
    stop on the same work and derive the same disposition again.
    A finding that waits for the operator's answer needs that answer also when
    the pass closes it: no agent decision can stand for the operator's action.
    """
    unresolved = {
        f for entry in covered for f in workflow_rules.unresolved_findings(entry)
    }
    if outcome == "partial" and not remaining:
        raise StateError(
            "a partial pass names the findings it leaves open: without them, the "
            "record cannot tell completed findings from open ones",
            "run the same command again with --remaining <finding> for each "
            "finding this pass leaves open",
        )
    if remaining and outcome != "partial":
        raise StateError(
            f"--remaining belongs to a partial pass, not {outcome!r}",
            "run the same command again without --remaining",
        )
    unknown = [f for f in remaining if f not in unresolved]
    if unknown:
        raise StateError(
            f"--remaining {unknown} are not unresolved findings of the covered "
            f"reviews: {sorted(unresolved)}",
            "pass --remaining with unresolved finding ids of the covered reviews",
        )
    for option, given in (
        ("--blocked", blocked),
        ("--operator-question", operator_question),
    ):
        if given and outcome not in ("partial", "record"):
            raise StateError(
                f"{option} belongs to a partial or record pass, not {outcome!r}: "
                "a closed finding has no work to stop",
                f"run the same command again without {option}",
            )
    open_now = {
        f for entry in covered for f in workflow_rules.remaining_findings(entry)
    }
    allowed = set(remaining) if outcome == "partial" else open_now
    decisions = {
        str(d.get("id")): d
        for d in ws.state.get("decisions") or []
        if isinstance(d, dict)
    }
    for finding, decision_id in blocked:
        if finding not in allowed:
            raise StateError(
                f"--blocked {finding} is not a finding that this pass leaves "
                f"remaining ({sorted(allowed)})",
                "block only a finding that the pass leaves open",
            )
        decision = decisions.get(decision_id)
        if decision is None or decision.get("decided_by") != "user":
            raise StateError(
                f"--blocked {finding}={decision_id}: "
                + (
                    "no such decision"
                    if decision is None
                    else "that decision was not the operator's (decided_by is "
                    f"{decision.get('decided_by')!r})"
                ),
                "name a decision with decided_by user: record the answer with "
                "`./adlc decide --by user` or `./adlc question answer --by user`",
            )
    _check_operator_questions(ws, covered, operator_question, blocked, allowed)
    as_of = (state.next_seq(ws.state), started)
    waiting = {
        (finding, str(entry.get("review") or ""))
        for entry in covered
        for finding, owner in workflow_rules.standing_stops(
            ws.state, entry, as_of
        ).items()
        if owner.startswith("Q")
    }
    stopped = workflow_rules.disposition(
        ws.state,
        tuple(str(entry.get("review") or "") for entry in covered),
        as_of,
    )
    closing = (
        set()
        if outcome == "record"
        else open_now - set(remaining) if outcome == "partial" else open_now
    )

    def made_in_this_run(finding: str, review: str) -> list[dict[str, Any]]:
        return [
            d
            for d in decisions.values()
            if workflow_rules.decides_finding(d, review, finding)
            and str(d.get("at") or "") >= started
        ]

    def refuse_agents_answer(finding: str, review: str) -> StateError:
        return StateError(
            f"{finding} in {review} waits for the operator's answer, and the "
            "decision recorded for it is not the operator's own",
            f"present the open question and record the answer with "
            f"`./adlc question answer {ws.slug} <Q> --by user --review "
            f"{review}`, or leave {finding} in --remaining",
        )

    # A pass that closes a waiting finding needs the operator's own answer,
    # also when other findings still have work, because only the disposition
    # run lists the waiting finding and an ordinary run could close it unasked.
    for finding, review in sorted(waiting - set(stopped)):
        if finding not in closing:
            continue
        made = made_in_this_run(finding, review)
        if not made or made[-1].get("decided_by") != "user":
            raise refuse_agents_answer(finding, review)
    for finding, review in stopped:
        made = made_in_this_run(finding, review)
        if not made:
            raise StateError(
                f"{finding} in {review} is stopped by the operator, and this run "
                "recorded no decision for it: the pass would derive the same "
                "disposition again",
                (
                    f"present the open question and record the answer with "
                    f"`./adlc question answer {ws.slug} <Q> --by user --review "
                    f"{review}`, then run this command again"
                    if (finding, review) in waiting
                    else f"run `./adlc decide {ws.slug} --question 'Decision for "
                    f"{finding} in {Path(review).name}' ... --review {review}`, "
                    "then run this command again"
                ),
            )
        leaves = outcome == "record" or finding in remaining
        if (finding, review) in waiting and made[-1].get("decided_by") != "user":
            raise refuse_agents_answer(finding, review)
        if leaves and made[-1].get("decided_by") != "user":
            raise StateError(
                f"{finding} stays remaining and the stop stands: only the "
                "operator's own decision lifts it",
                f"record the pass without {finding} in --remaining, or record the "
                "decision with `--by user`",
            )


def _check_operator_questions(
    ws: Workspace,
    covered: list[dict[str, Any]],
    operator_question: tuple[tuple[str, str], ...],
    blocked: tuple[tuple[str, str], ...],
    allowed: set[str],
) -> None:
    """Refuse an `--operator-question` that names no open question for its finding.

    The question text carries the review, because an open question has no
    review field: `Decision for <finding> in <review path>: <what is needed>`.
    An answered question leaves `open_questions`, so only a new wait is checked.
    """
    paths = {str(entry.get("review") or "") for entry in covered}
    open_questions = {
        str(q.get("id")): str(q.get("question") or "")
        for q in ws.state.get("open_questions") or []
        if isinstance(q, dict)
    }
    for finding, question_id in operator_question:
        if finding not in allowed:
            raise StateError(
                f"--operator-question {finding} is not a finding that this pass "
                f"leaves remaining ({sorted(allowed)})",
                "name only a finding that the pass leaves open",
            )
        if any(finding == name for name, _ in blocked):
            raise StateError(
                f"{finding} is in --blocked and in --operator-question: it is "
                "stopped by a decision or waits for an answer, not both",
                f"run the same command again with {finding} in one option only",
            )
        text = open_questions.get(question_id)
        head, _, _ = (text or "").partition(":")
        words = head.split()
        if (
            text is None
            or lifecycle.finding_decision_id(text) != finding
            or len(words) != 5
            or words[3] != "in"
            or words[4] not in paths
        ):
            raise StateError(
                f"--operator-question {finding}={question_id}: "
                + (
                    f"no open question {question_id}"
                    if text is None
                    else f"{question_id} does not read "
                    f"'Decision for {finding} in <review path>: <what is needed>' "
                    f"for one covered review ({sorted(paths)})"
                ),
                f"open it with `./adlc question add {ws.slug} 'Decision for "
                f"{finding} in <review path>: <what the finding requires and why "
                "no worker can produce it>' --class engineering-structural "
                "--default '<default>'`, then run this command again",
            )


def _collect_usage(
    ws: Workspace,
    *,
    tool: str,
    started: str,
    ended: str,
    ref: str,
    start: dict[str, str] | None = None,
) -> list[str]:
    """This session's measured usage for one run, as the collector's row.

    When the harness's own state cannot state the usage, the run's usage
    reads as unavailable rather than zero: it has no row, or, when its
    assignment saved how it started (`start`), a row without `usage`, so the
    saved start is not lost.
    """
    from adlc import collector, lead

    if lead.enabled(ws.state):
        if tool != ws.state["lead"]["owner"]["tool"]:
            return []  # The child import collects the critic's exact session.
        lead.collect_owner_usage(ws)
        return ["updated the measured Lead session total; unavailable values remain unknown"]
    usage = collector.session_usage(ws.root, tool, started, ended)
    if usage is not None or start:
        collector.append_row(
            ws.state,
            started=started,
            ended=ended,
            ref=ref,
            source=tool,
            usage=usage,
            session=collector.own_session(tool),
            start=start,
        )
    if usage is None:
        return [f"usage of {ref}: unavailable from the {tool} session state"]
    return [f"recorded the measured usage of {ref}"]


def present(
    ws: Workspace,
    instant: str,
    *,
    dispatched: str,
    tool: str,
    writer: coordination.Assignment | None = None,
) -> list[str]:
    """Measure one presentation-only launch as a closed `agent` row.

    Run by the presenting worker immediately before it shows the approval
    question: the row starts at the dispatch instant the driver observed
    before it attached the worker and ends now, so the operator's answer time
    is outside it. The presenting session's usage in that window is attached
    when its harness state states it. A second presentation of the same
    approval, after a restart, is a second row.
    """
    from adlc import collector
    rows = ws.state.setdefault("execution", [])
    owed = owed_approval_seq(ws.state)
    if not owed:
        raise StateError(
            "no approval is owed, so there is no presentation to measure",
            f"run `./adlc status {ws.slug}` to see what the feature waits for",
        )
    # The record validator refuses a malformed instant and one later than now
    # (an interval that ends before it starts) at the one save boundary.
    used = {str(r.get("ref")) for r in rows if r.get("kind") == "agent"}
    ref, count = f"wait-{owed}", 1
    while ref in used:
        count += 1
        ref = f"wait-{owed}-{count}"
    usage = collector.session_usage(ws.root, tool, dispatched, instant)
    collector.append_row(
        ws.state,
        started=dispatched,
        ended=instant,
        ref=ref,
        source=tool,
        usage=usage,
        session=collector.own_session(tool),
        start=writer.start_fact("present") if writer else None,
    )
    ws.state["updated"] = instant
    measured = "with its measured usage" if usage else "usage unavailable"
    return [f"measured the presentation {ref} from {dispatched}, {measured}"]


def approval_subject(ws: Workspace) -> str:
    """What the owed approval decides, in the words the operator is shown.

    An approval after a completion approves the object that completion ended,
    or is a read point with nothing to approve; either way it names the next
    stage. An approval stop inside an open run is a recorded question
    (`approve`).
    """
    completed = _last_completed(ws.state)
    following = workflow_rules.derive_next_stage(ws.state)
    hold = stops.completion_hold(
        ws.state, completed=completed, successor=following.stage
    )
    return f"{hold or 'continue'} after {completed}; next: {following.text}"


def _last_completed(record: dict[str, Any]) -> str:
    """The stage of the latest non-repair completion: a history entry, or a resolve pass."""
    latest, stage = -1, ""
    for entry in record.get("history") or []:
        if entry.get("stage") == "implement" and entry.get("repair") is True:
            continue
        if int(entry.get("seq") or 0) > latest:
            latest, stage = int(entry.get("seq") or 0), str(entry.get("stage") or "")
        for result in entry.get("resolution") or []:
            if int(result.get("seq") or 0) > latest:
                latest, stage = int(result.get("seq") or 0), "resolve"
    return stage


def _approval_lines(ws: Workspace) -> list[str]:
    """What the finishing worker presents, and the command that records the answer."""
    return [
        f"approval: {ws.slug} — {approval_subject(ws)}",
        "present it in your terminal after `./adlc commit`, with the documents this "
        "stage wrote for the operator to read; answers: go, stop, explain",
        f"record the answer: `./adlc approve {ws.slug} --answer go`, or "
        f"`./adlc approve {ws.slug} --answer stop --reason '<the operator's words>'`, "
        f"then commit the record with `./adlc commit {ws.slug} --message "
        f"'approve({ws.slug}): <the answer>'`",
    ]


def approve(ws: Workspace, instant: str, *, answer: str, reason: str) -> list[str]:
    """Record the operator's answer to the approval that the latest
    completion owes.

    `go` records a `user` decision on the approval's subject, so a restart or
    a later `begin` never asks again; `stop` records the reason, and the
    approval stays owed, because the feature stays held until the operator
    decides otherwise. `explain` is a new presentation by the worker and
    records nothing, so it is not an answer here.

    Inside an open run no completion owes an approval: a plan-declared
    approval stop there is a recorded `product` question, because no
    completion marks that the run reached its stop.
    """
    run = lifecycle.open_run(ws.state)
    if run is not None:
        raise StateError(
            f"no completion approval is owed inside the open {run.get('stage')} "
            "run; an approval stop inside a run is a recorded question",
            f"run `./adlc question add {ws.slug} 'approval: continue the "
            f"{run.get('stage')} run past its approval stop: <stop>' --class "
            "product --default stop`, show it with your question tool, and record "
            f"the answer with `./adlc question answer {ws.slug} <Q> --by user "
            "--decision '<the answer>' --default-accepted true|false`",
        )
    if not approval_owed(ws.state):
        raise StateError(
            "no approval is owed, so there is nothing to answer",
            f"run `./adlc status {ws.slug}` to see what the feature waits for",
        )
    if answer == "stop" and not reason.strip():
        raise StateError(
            "a stop records the operator's reason",
            "pass --reason with the operator's words",
            "stop-or-resume",
        )
    subject = approval_subject(ws)
    applied = decide(
        ws,
        instant,
        question=f"approval: {subject}",
        decision="go" if answer == "go" else f"stop — {reason.strip()}",
        by="user",
        klass="product",
    )
    if answer == "go":
        return [*applied, f"approved: {subject}"]
    return [*applied, f"held: {subject}; the approval stays owed"]


def _refuse_critic_operator_wait(ws: Workspace, what: str) -> None:
    """A critic asks the operator nothing: its run ends with its report, so no
    worker presents what it opened, and `begin` refuses every later stage
    while a mandatory question stays open. The coordinator then pointed the
    operator at a terminal that showed no question."""
    run = lifecycle.open_run(ws.state)
    stage = str(run.get("stage") or "") if run else ""
    if stage in workflow_rules.CRITIC_STAGES:
        raise StateError(
            f"a {stage} critic asks the operator nothing, so no worker would "
            f"present {what}",
            "record the decision as a finding with its class and your proposed "
            "decision in the review report; the author's resolve decides it or "
            "asks the operator, as the workflow reserves it",
        )


def open_wait(
    ws: Workspace,
    kind: str,
    reason: str,
    instant: str,
    *,
    writer: coordination.Assignment | None = None,
    part: str = "",
    trial_report: str = "",
    retain_parts: tuple[str, ...] = (),
) -> list[str]:
    """Apply `p4-explicit-waits`: record a wait the stage really waited on."""
    from adlc import coordination

    coordination.require_replacement_run(ws, writer)
    if kind not in execution.WAIT_KINDS:
        raise StateError(
            f"wait kind {kind!r} is not one of {execution.WAIT_KINDS}",
            f"pass --kind with one of {execution.WAIT_KINDS}",
        )
    allowed = execution.REASONS[kind]
    if reason not in allowed:
        raise StateError(
            f"{kind} reason {reason!r} is not one of {allowed}",
            f"pass --reason with one of {allowed}",
        )
    if kind == "human-wait" and reason != "acceptance":
        # The operator waits only for a shown question, and the question hook
        # records it; a wait row written before the display stated a wait
        # with no question on any screen.
        raise StateError(
            "an operator wait is recorded only for a shown question",
            "show the question with your question tool; the hook records it",
        )
    if kind == "human-wait":
        _refuse_critic_operator_wait(ws, "the wait")
    rows = ws.state.setdefault("execution", [])
    existing = _open_row(rows, kind)
    binding: dict[str, Any] = {}
    shown: list[str] = []
    if kind == "human-wait" and reason == "acceptance":
        run = lifecycle.open_run(ws.state)
        if run is None or run.get("stage") != "accept" or not trial_report:
            raise StateError(
                "an acceptance wait needs an open accept run and --trial-report",
                "prepare the finite Trial table and open its next named part",
            )
        trial = acceptance.prepare(ws.root, ws.state, run, trial_report, retain_parts)
        pending = acceptance.next_part(ws.state, trial)
        # A refusal saves nothing, so each one names the same command with the
        # one change that succeeds, keeping any --retain-part values.
        if part != pending:
            if pending:
                raise StateError(
                    f"part {pending} is pending: open its wait with --part {pending}",
                    f"run the same command with --part {pending}",
                )
            raise StateError(
                "every part is answered or retained, so no part wait opens; "
                "`wait open` without --part freezes the trial",
                f"run the same command without --part, then `./adlc finish {ws.slug}`",
            )
        # An unfinished old run's wait has no part binding: it takes the
        # pending part, or ends here when no part is pending, so no
        # unanswerable acceptance wait stays open.
        unbound = (
            existing
            if existing
            and existing.get("reason") == "acceptance"
            and not existing.get("acceptance")
            else None
        )
        if not pending:
            applied = [
                "froze the trial: every part is answered or retained, so no wait opened"
            ]
            if unbound is not None:
                unbound["ended"] = instant
                applied.append(
                    "closed the unbound acceptance wait: every part is answered or retained"
                )
            return [
                *applied,
                f"next: `./adlc finish {ws.slug} --verdict <accepted|defects> "
                f"--review {trial_report}`",
            ]
        binding = {"part": part, "revision": trial["revision"]}
        shown = acceptance.presentation(ws.root, ws.state, trial, part)
        if unbound is not None:
            unbound["acceptance"] = binding
            return [f"bound the unfinished acceptance wait to {part}", *shown]
    elif part or trial_report or retain_parts:
        raise StateError(
            "part arguments belong only to acceptance human waits",
            "drop the acceptance arguments",
        )
    if existing is not None:
        raise StateError(
            f"a {kind} row is already open",
            f"close it with `./adlc wait close {ws.slug} --kind {kind}`",
        )
    rows.append(
        {
            "seq": state.next_seq(ws.state),
            "kind": kind,
            "started": instant,
            "ended": None,
            "reason": reason,
            **({"acceptance": binding} if binding else {}),
        }
    )
    return [f"opened the {reason} {kind}", *shown]


def close_wait(
    ws: Workspace,
    kind: str,
    instant: str,
    *,
    disposition: str = "",
    operator_words: str = "",
    reason: str = "",
) -> list[str]:
    rows = ws.state.setdefault("execution", [])
    row = _open_row(rows, kind)
    if row is None:
        raise StateError(
            f"no {kind} row is open",
            f"open one with `./adlc wait open {ws.slug} --kind {kind} "
            "--reason <reason>`, or leave the gap unclassified",
        )
    if kind == "human-wait":
        from adlc import coordination

        coordination.guard_recovery_wait(ws, row)
    if kind == "human-wait" and row.get("reason") == "acceptance":
        linear.refuse_secret_shaped(operator_words, "--operator-words")
        linear.refuse_secret_shaped(reason, "--reason")
        binding = acceptance.answer_binding(
            ws.state, row, disposition, operator_words, reason
        )
        run = lifecycle.open_run(ws.state)
        if run is None or run.get("stage") != "accept" or not run.get("trial"):
            raise StateError(
                "the part answer needs its active trial",
                "prepare the named part wait",
            )
        acceptance.prepare(ws.root, ws.state, run, run["trial"]["report"])
        applied = decide(
            ws,
            instant,
            question=f"acceptance part: {binding['part']}",
            decision=operator_words,
            by="user",
            klass="product",
        )
        ws.state["decisions"][-1]["acceptance"] = binding
        row["ended"] = instant
        return [*applied, f"closed acceptance part {binding['part']}: {disposition}"]
    if disposition or operator_words:
        raise StateError(
            "part answer arguments belong only to acceptance human waits",
            "drop the acceptance answer arguments",
        )
    if kind == "human-wait" and row.get("reason") != "model-switch":
        raise StateError(
            "an operator wait ends at the answer, which the question hook records",
            "show the question with your question tool; the hook records it",
        )
    # An agent repeats the reason it opened the wait with, which names this
    # wait; another reason names a wait that is not open.
    if reason.strip() and reason.strip() != row.get("reason"):
        raise StateError(
            f"the open {kind} has the reason {row.get('reason')!r}, not "
            f"{reason.strip()!r}",
            f"close it with `--reason {row.get('reason')}` or without --reason",
        )
    row["ended"] = instant
    return [f"closed the {row.get('reason')} {kind}"]


def pause(ws: Workspace, instant: str) -> list[str]:
    """Apply `p4-explicit-waits` for a stage the user stops to continue later."""
    rows = ws.state.setdefault("execution", [])
    if _open_row(rows, "pause") is not None:
        raise StateError(
            "a pause row is already open",
            f"continue the run with `./adlc begin next {ws.slug} --tool <tool>`",
        )
    rows.append(
        {
            "seq": state.next_seq(ws.state),
            "kind": "pause",
            "started": instant,
            "ended": None,
        }
    )
    return ["opened the pause; the next `begin` for this stage continues the run"]


def start_phase(
    ws: Workspace,
    phase: str,
    instant: str,
    *,
    writer: coordination.Assignment | None = None,
) -> list[str]:
    """Apply `p2-phases`: open a phase row inside the open implement run."""
    from adlc import coordination

    coordination.require_replacement_run(ws, writer)
    rows = ws.state.setdefault("execution", [])
    run = lifecycle.open_run(ws.state)
    if run is None or run.get("stage") != "implement":
        raise StateError(
            "a phase row lies inside an implement run in progress, and none is open",
            f"run `./adlc begin implement {ws.slug} --tool <tool>` first",
        )
    if run.get("repair") is True:
        raise StateError(
            "a repair implement run has no phase target or phase interval",
            f"verify and finish with `./adlc finish {ws.slug} --verdict done|failed ...`",
        )
    targeted = [str(item) for item in run.get("phases") or []]
    if "phases" in run and phase not in targeted:
        raise StateError(
            f"phase {phase!r} is not in this run's target {targeted}: a run "
            "executes only the phases it was opened for",
            "start one of the targeted phases, or open a new run with an "
            "explicit --target that names this phase",
        )
    plan = str((ws.state.get("documents") or {}).get("plan") or "")
    precondition = documents.phase_preconditions(
        (ws.root / plan).read_text(encoding="utf-8") if plan else ""
    ).get(phase)
    if precondition is not None and precondition.kind == "operator":
        _, action = documents.phase_answer(ws.state, phase)
        approved = action in ("proceed", "complete-changed")
        if not approved or ws.state.get("open_questions"):
            raise StateError(
                f"{phase} requires its operator approval before dependent work",
                "show the phase's question with your question tool, and record the "
                "operator's substantive phase action before phase start; a blocking "
                "answer finishes blocked without phase start",
                "approval",
            )
    open_phase = _open_row(rows, "phase")
    if open_phase is not None:
        raise StateError(
            f"phase {open_phase.get('phase')!r} is still open; end it before "
            "starting the next one",
            f"run `./adlc phase end {ws.slug} {open_phase.get('phase')}`",
        )
    rows.append(
        {
            "seq": state.next_seq(ws.state),
            "kind": "phase",
            "started": instant,
            "ended": None,
            "phase": phase,
        }
    )
    return [f"opened phase {phase}"]


def end_phase(
    ws: Workspace,
    phase: str,
    instant: str,
    notes: str = "",
    *,
    writer: coordination.Assignment | None = None,
) -> list[str]:
    from adlc import collector, coordination

    coordination.require_replacement_run(ws, writer)
    linear.refuse_secret_shaped(notes, "--notes")
    _refuse_retired_note_label(notes, "--notes")
    rows = ws.state.setdefault("execution", [])
    row = _open_row(rows, "phase")
    if row is None:
        raise StateError(
            "no phase row is open",
            f"open one with `./adlc phase start {ws.slug} {phase}`",
        )
    if row.get("phase") != phase:
        raise StateError(
            f"the open phase is {row.get('phase')!r}, not {phase!r}",
            f"run `./adlc phase end {ws.slug} {row.get('phase')}`",
        )
    row["ended"] = instant
    if notes:
        row["notes"] = notes
    lines = [f"closed phase {phase}"]
    run = lifecycle.open_run(ws.state)
    if run is not None and phase in _assigned_phases(ws)[:-1]:
        # The decision precedes the phase's checks, because a hand-off makes
        # this phase the last of its assignment, which owes the derived run.
        check = collector.context_check(
            collector.context_log(ws.root, str(run.get("tool") or ""), os.environ),
            [*collector.phase_windows(ws.state), (str(run["started"]), instant)],
        )
        run["context_check"] = check
        counts = collector.context_text(check)
        lines.append(
            f"context check: hand-off ({counts}); this phase is the last of this "
            f"session: run `./adlc verify {ws.slug} --debug` after the static "
            "check and before finish, and report worker_done after its commit"
            if check["decision"] == collector.HAND_OFF
            else f"context check: continue ({counts}); after this phase's commit, "
            "begin the next assigned phase in this session"
        )
    return lines


def dispose_phase(
    ws: Workspace,
    instant: str,
    phase: str,
    *,
    status: str,
    reason: str,
    by: str,
    destination: str = "",
) -> list[str]:
    """Cancel or transfer an unimplemented required phase by user decision.

    Absence from the plan is never a cancellation, so this is the one way a
    required phase leaves the required set. It runs inside a resolve cycle,
    so the decision names the review being resolved. The entry stays in the inventory
    with its new status, so the phase remains visible in every report.
    """
    run = lifecycle.open_run(ws.state)
    if run is None or run.get("stage") != "resolve":
        raise StateError(
            f"a phase is {status} inside a resolve cycle, and none is open",
            f"run `./adlc begin resolve {ws.slug} --tool <tool>` for the review",
        )
    if by != "user":
        raise StateError(
            f"a phase is {status} by the user's explicit approval, never by default",
            "run the same command again with --by user after the user confirms",
            "approval",
        )
    review = _current_review(ws)
    pending = [
        str(a.get("id"))
        for a in ws.state.get("spec_amendments") or []
        if isinstance(a, dict) and a.get("status") != "shipped"
    ]
    if pending:
        raise StateError(
            f"amendments {pending} are still pending: every specification change "
            "the removal requires ships before the phase leaves the required set",
            f"ship them with `./adlc amend ship {ws.slug} ...` first",
        )
    entry = next(
        (
            item
            for item in ws.state.get("phases") or []
            if isinstance(item, dict) and item.get("id") == phase
        ),
        None,
    )
    if entry is None:
        raise StateError(
            f"phase {phase!r} is not in the frozen inventory",
            "name one of the inventory phases `./adlc status` lists",
        )
    if entry.get("status") != "required":
        raise StateError(
            f"phase {phase!r} is already {entry.get('status')} by "
            f"{entry.get('decision')}",
            "nothing to do",
        )
    if phase in workflow_rules.coverage(ws.state).implemented:
        raise StateError(
            f"phase {phase!r} is implemented: an implemented phase is never "
            "cancelled or transferred, only reviewed",
            "run the code review the record derives for it",
        )
    if status == "transferred":
        if not destination or not workspace.existing_workspace_dirs(
            ws.root, destination
        ):
            raise StateError(
                f"destination {destination!r} is not an active or archived "
                "feature workspace: a transfer names where the work now lives",
                f"pass --destination with a slug under {workspace.features_dir(ws.root).as_posix()}/",
            )
        question = f"transfer {phase} to {destination}"
    else:
        question = f"cancel {phase}"
    applied = decide(
        ws,
        instant,
        question=question,
        decision=reason,
        by=by,
        klass="engineering-structural",
        review=review,
    )
    entry["status"] = status
    entry["decision"] = str(ws.state["decisions"][-1]["id"])
    if status == "transferred":
        entry["destination"] = destination
    return [*applied, f"{status} phase {phase} by {entry['decision']}"]


def current_stage(ws: Workspace) -> str:
    """The stage a record write belongs to: the open run's, else the last one."""
    run = lifecycle.open_run(ws.state)
    return str(run.get("stage")) if run else str(ws.state.get("stage"))


def observe(
    ws: Workspace,
    instant: str,
    *,
    kind: str,
    note: str,
    operator: bool = False,
    tool: str = "",
    subject: str | None = None,
) -> list[str]:
    """Record one process note in the recording party's own words.

    Its lines are joined into one, and a repair note is stored in its
    canonical form. The note is refused before any write when it breaks the
    shape or looks like a credential: the record is committed and its notes
    are posted on the Linear issue, where pasted text cannot be recalled.
    """
    from adlc import coordination

    about = coordination.checked_subject(kind, subject)
    note = observations.one_line(note)
    if kind == observations.DELIVERY_REPAIR:
        note = coordination.repair_note(ws.root, ws.slug, ws.state, note)
    found = observations.note_problems(note, "--note", kind)
    if found:
        raise StateError(found[0], "state the event in one line of your own words")
    linear.refuse_secret_shaped(note, "--note")
    _refuse_retired_note_label(note, "--note")
    run = lifecycle.open_run(ws.state)
    history = [e for e in ws.state.get("history") or [] if isinstance(e, dict)]
    env_tool = os.environ.get(runtime_identity.LAUNCH_TOOL, "").strip()
    if env_tool not in execution.TOOLS:
        env_tool = ""
    delivery_tool = ""
    if not tool and run is None and not env_tool and execution.close_entry(ws.state) is not None:
        driver_path = ws.directory / coordination.STATE_FILE
        if driver_path.is_file():
            try:
                saved_driver = coordination.DriverState.load(
                    driver_path, ws.slug, str(ws.root.resolve())
                )
            except StateError:
                saved_driver = None
            if (
                saved_driver is not None
                and saved_driver.assignment is not None
                and coordination._is_delivery(saved_driver.assignment)
                and saved_driver.assignment.tool in execution.TOOLS
            ):
                delivery_tool = saved_driver.assignment.tool
    recorded_by = (
        tool
        or (str(run.get("tool") or "") if run else "")
        or env_tool
        or delivery_tool
        or (str(history[-1].get("tool") or "") if history else "")
    )
    if not recorded_by:
        raise StateError(
            "no open run or history entry names the tool that records this note",
            f"run the same command with --tool <one of {', '.join(execution.TOOLS)}>",
        )
    stage = current_stage(ws)
    # Coordinator notes written here use the agent source, which the close
    # gate accepts for an assessment.
    source = "operator" if operator else "agent"
    if execution.close_entry(ws.state) is not None and run is None:
        # After close a record write would leave an uncommitted file, and the
        # delivery refuses a dirty checkout, so the operator would approve it
        # again; the saved state holds the note for exact Linear publication.
        path = ws.directory / coordination.STATE_FILE
        with coordination.coordination_lock(path):
            saved = coordination.DriverState.load(path, ws.slug, str(ws.root.resolve()))
            coordination.record_observation(
                saved,
                kind,
                instant,
                stage=stage,
                tool=recorded_by,
                source=source,
                note=note,
                subject=about,
            )
            saved.save(path)
            publication = linear.publish_notes(linear.client(), ws)
        return [
            f"saved a {kind} note at {stage}; coordinator usage after the cutoff is excluded",
            "publication: " + json.dumps(publication, ensure_ascii=True),
        ]
    observations.add_to_record(
        ws.state,
        {
            "at": instant,
            "stage": stage,
            "source": source,
            "tool": recorded_by,
            "kind": kind,
            "count": 1,
            "note": note,
            **({"subject": about} if about else {}),
        },
    )
    state.save(ws)
    return [f"recorded a {kind} note at {stage}"]


def decide(
    ws: Workspace,
    instant: str,
    *,
    question: str,
    decision: str,
    by: str,
    klass: str,
    review: str = "",
    promoted: str = "",
    default: str = "",
    default_accepted: bool | None = None,
    phase_action: str = "",
) -> list[str]:
    """Append one decision under the decision policy, or a recorded default.

    This is the only writer of a decision, so the class is required here rather
    than at the command line: `phase cancel`, `phase transfer`, and a risk
    acceptance all arrive through this function, and a check that lived in the
    argument parser would leave those three writing unclassified decisions.
    """
    if klass not in lifecycle.DECISION_CLASSES:
        raise StateError(
            f"decision class {klass!r} is not one of {lifecycle.DECISION_CLASSES}",
            f"pass --class with one of {lifecycle.DECISION_CLASSES}",
        )
    if (
        workflow_rules.risk_acceptance_stage({"question": question}) == "plan-review"
        and ws.state.get("risk") != "low"
    ):
        raise StateError(
            "a plan-review skip can be accepted only at low risk",
            "run the plan review required by the feature's risk",
        )
    # Closed records still hold this acceptance and validate, but the merge
    # skip it lifted is gone: a new one would record a decision nothing reads.
    if (
        workflow_rules.risk_acceptance_stage({"question": question})
        == workflow_rules.FULL_VERIFICATION_SKIP
    ):
        raise StateError(
            f"{workflow_rules.FULL_VERIFICATION_SKIP} accepts no skip any more: "
            "`./adlc merge` runs the reach verification of the merge candidate, "
            "which nothing skips",
            "prepare the merge; repair a failed run on the feature branch",
        )
    stage = current_stage(ws)
    if stage == "resolve" and not review:
        raise StateError(
            "a decision taken in a resolve cycle names the review it served: "
            "pass --review <the review report path>",
            "run the same command again with --review <the review report path>",
        )
    identifier = state.next_id(ws.state, "D")
    entry: dict[str, Any] = {
        "id": identifier,
        "at": instant,
        "stage": stage,
        "review": review,
        "question": question,
        "decision": decision,
        "decided_by": by,
        "class": klass,
        "promoted": promoted,
    }
    if default:
        entry["default"] = default
    if default_accepted is not None:
        entry["default_accepted"] = default_accepted
    if phase_action:
        entry["phase_action"] = phase_action
    action_problems = lifecycle.phase_action_problems(entry)
    if action_problems:
        raise StateError(
            "; ".join(action_problems),
            "record the phase action authorized by the saved answer",
        )
    if documents.approval_phase(question) and (
        not decision.strip() or decision.strip().lower() == "explain"
    ):
        raise StateError(
            "no substantive answer was supplied; no decision was recorded",
            "keep the question open",
            "question",
        )
    ws.state.setdefault("decisions", []).append(entry)
    return [f"recorded {identifier} at {stage}"]


def normalize_phase_answer(ws: Workspace, identifier: str, action: str) -> list[str]:
    """Fill action metadata without replacing an operator's words or decision."""
    answer = next(
        (d for d in ws.state.get("decisions") or [] if d.get("id") == identifier), {}
    )
    phase = documents.approval_phase(str(answer.get("question") or ""))
    latest, _ = documents.phase_answer(ws.state, phase) if phase else ({}, "")
    if not phase or latest is not answer:
        raise StateError(
            "normalization requires the latest answer for an exact phase subject",
            "read the applicable phase answer",
        )
    if "phase_action" in answer and answer["phase_action"] != action:
        raise StateError(
            "a recorded phase action cannot be replaced",
            "retain the action; only a later operator answer can supersede it",
        )
    proposed = {**answer, "phase_action": action}
    problems = lifecycle.phase_action_problems(proposed)
    if problems:
        raise StateError(
            "; ".join(problems), "record only the action the existing answer authorizes"
        )
    answer["phase_action"] = action
    return [
        f"recorded phase action {action} on {identifier}; retained the operator's answer"
    ]


def accept_risk(
    ws: Workspace, instant: str, *, review_stage: str, decision: str, by: str
) -> list[str]:
    """Record a user risk acceptance, in its one question form, for a review skip."""
    if review_stage not in workflow_rules.SKIPPABLE_REVIEWS:
        raise StateError(
            f"{review_stage!r} is not a skippable review: "
            f"{sorted(workflow_rules.SKIPPABLE_REVIEWS)}",
            "pass --risk-acceptance with one of the stages above",
        )
    if by != "user":
        raise StateError(
            "only the user accepts a review skip",
            "get the user's written acceptance, then run the same command with "
            "--by user",
            "risk-acceptance",
        )
    return decide(
        ws,
        instant,
        question=workflow_rules.risk_acceptance_question(review_stage),
        decision=decision,
        by=by,
        klass="security",
    )


def add_question(
    ws: Workspace,
    text: str,
    *,
    klass: str,
    default: str = "",
    writer: coordination.Assignment | None = None,
) -> list[str]:
    """Open a durable question, stating its class and the agent's own answer.

    The default is what the agent would do unasked. Recording it before the
    answer arrives is what lets the record say later whether asking changed
    anything: without it, an answer and the agent's own view are the same text
    and nobody can tell them apart.
    """
    from adlc import coordination

    coordination.require_replacement_run(ws, writer)
    _refuse_critic_operator_wait(ws, "the question")
    if klass not in lifecycle.DECISION_CLASSES:
        raise StateError(
            f"question class {klass!r} is not one of {lifecycle.DECISION_CLASSES}",
            f"pass --class with one of {lifecycle.DECISION_CLASSES}",
        )
    if klass == lifecycle.AGENT_CLASS:
        raise StateError(
            f"an {lifecycle.AGENT_CLASS} question is not asked: it is the "
            "agent's to answer",
            "take the default and list it in the completion report",
        )
    if not default and klass != "security":
        raise StateError(
            "a question states the default the agent would take unasked: "
            "pass --default",
            "run the same command again with --default <what you would do>",
        )
    identifier = state.next_id(ws.state, "Q")
    entry: dict[str, Any] = {
        "id": identifier,
        "stage": current_stage(ws),
        "question": text,
        "class": klass,
    }
    if default:
        entry["default"] = default
    ws.state.setdefault("open_questions", []).append(entry)
    return [f"opened {identifier}"]


def answer_question(
    ws: Workspace,
    instant: str,
    identifier: str,
    *,
    decision: str,
    by: str,
    review: str = "",
    default_accepted: bool | None = None,
    phase_action: str = "",
) -> list[str]:
    """Record the answer and close the question in one validated save.

    Two writes would let a failure between them lose the answer or hand the
    number back: the decision anchors the question with a `[Q<n>]` prefix, and
    that prefix is what keeps the number spent even though the question is gone.
    The question's class, its proposed default, and whether that default stood
    all move onto the decision for the same reason: the question row is deleted
    here, so anything it knows that is not copied is lost.
    """
    if not decision.strip() or decision.strip().lower() == "explain":
        raise StateError(
            "no substantive answer was supplied; the question stays open",
            "repair the explanation and wait for the operator's answer",
            "question",
        )
    questions = ws.state.setdefault("open_questions", [])
    match = next(
        (q for q in questions if isinstance(q, dict) and q.get("id") == identifier),
        None,
    )
    if match is None:
        open_ids = [q.get("id") for q in questions if isinstance(q, dict)]
        raise StateError(
            f"no open question {identifier!r}; open: {open_ids}",
            f"answer one of {open_ids}, or open a new question with "
            f"`./adlc question add {ws.slug} --question <text>`",
        )
    stage = current_stage(ws)
    if stage == "resolve":
        review = _resolve_review(ws, review)
    default = str(match.get("default", ""))
    if default and default_accepted is None:
        raise StateError(
            f"{identifier} proposed a default, so its answer says whether that "
            "default stood: pass --default-accepted true|false",
            "run the same command again with --default-accepted true or false",
        )
    applied = decide(
        ws,
        instant,
        question=f"[{identifier}] {match['question']}",
        decision=decision,
        by=by,
        klass=str(match.get("class", "product")),
        review=review,
        default=default,
        default_accepted=default_accepted if default else None,
        phase_action=phase_action,
    )
    questions.remove(match)
    return [f"{applied[0]}, answering {identifier}"]


def _resolve_review(ws: Workspace, review: str) -> str:
    """The review an answer taken during a resolve cycle serves."""
    covered = [str(entry["review"]) for entry in workflow_rules.open_reviews(ws.state)]
    if not covered:
        raise StateError(
            "no review is open, so this resolve cycle covers none: the answer "
            "cannot name the review it serves",
            "record the decision outside a resolve run, after `./adlc finish`",
        )
    if not review:
        raise StateError(
            "during resolve, --review names the review this answer serves; "
            f"this cycle covers {covered}",
            f"run the same command again with --review from {covered}",
        )
    if review not in covered:
        raise StateError(
            f"{review!r} is not covered by this cycle: {covered}",
            f"pass --review from {covered}",
        )
    return review


def _declaration_position(ws: Workspace) -> str:
    """The flow stage a declaration belongs to: the open run's, else the last
    finished one; during a resolve run that is the critic being resolved."""
    flow_stages = stops.flow().stages
    stage = current_stage(ws)
    return stage if stage in flow_stages else str(ws.state.get("stage") or "")


def _judge_lines(ws: Workspace, entry: dict[str, Any]) -> list[str]:
    """Who judges one amendment, as `amend add` and the briefs name it."""
    judge = stops.amendment_judge(ws.state, entry)
    effect = stops.BEHAVIOUR if stops.is_behaviour(entry) else stops.WORDING
    if judge:
        return [f"{entry['id']} ({effect}) is judged by {judge}"]
    return [
        f"{entry['id']} ({effect}) has no critic left: the author who "
        "ships or adds it checks the amended passage and its effect against the "
        "originating review's criteria"
    ]


def add_amendment(
    ws: Workspace,
    instant: str,
    *,
    document: str,
    section: str,
    current: str,
    intended: str,
    effect: str = stops.BEHAVIOUR,
) -> list[str]:
    """Declare one authoritative passage this feature supersedes."""
    for name, value in (
        ("document", document),
        ("section", section),
        ("current", current),
        ("intended", intended),
    ):
        if not value.strip():
            raise StateError(
                f"--{name} text must not be blank",
                f"supply nonblank text for --{name}",
            )
    identifier = state.next_id(ws.state, "A")
    entry = {
        "id": identifier,
        "document": document,
        "section": section,
        "current": current,
        "intended": intended,
        "effect": effect,
        "declared_in": _declaration_position(ws),
        "status": "pending",
        "shipped_in": "",
    }
    ws.state.setdefault("spec_amendments", []).append(entry)
    return [
        f"declared {identifier} against {document}",
        *_judge_lines(ws, entry),
    ]


def edit_amendment(
    ws: Workspace,
    identifier: str,
    *,
    section: str | None,
    current: str | None,
    intended: str | None,
    effect: str | None = None,
) -> list[str]:
    """Correct supplied text on one pending amendment without changing its identity."""
    amendments = ws.state.get("spec_amendments") or []
    match = next(
        (a for a in amendments if isinstance(a, dict) and a.get("id") == identifier),
        None,
    )
    if match is None:
        raise StateError(
            f"no declared amendment {identifier!r}",
            f"pass a declared amendment id from {ws.path.relative_to(ws.root)}",
        )
    if match.get("status") != "pending":
        raise StateError(
            f"amendment {identifier!r} is not pending; shipped entries cannot be edited",
            f"declare a new amendment with `./adlc amend add {ws.slug} ...`",
        )
    replacements = {
        name: value
        for name, value in (
            ("section", section),
            ("current", current),
            ("intended", intended),
            ("effect", effect),
        )
        if value is not None
    }
    if not replacements:
        raise StateError(
            "an amendment edit needs at least one replacement field",
            "pass --section, --current, --intended, or --effect with replacement text",
        )
    for name, value in replacements.items():
        if not value.strip():
            raise StateError(
                f"--{name} replacement text must not be blank",
                f"supply nonblank text for --{name}, or omit it to keep its current value",
            )
    if effect == stops.BEHAVIOUR and not stops.is_behaviour(match):
        # A corrected declaration needs a critic that still runs: the next
        # critic after a past `specification` can be a `spec-review` that
        # already ran, so the entry moves to the current position.
        match["declared_in"] = _declaration_position(ws)
    match.update(replacements)
    return [f"edited {identifier}: {', '.join(replacements)}", *_judge_lines(ws, match)]


def ship_amendment(ws: Workspace, identifier: str, shipped_in: str) -> list[str]:
    amendments = ws.state.get("spec_amendments") or []
    match = next(
        (a for a in amendments if isinstance(a, dict) and a.get("id") == identifier),
        None,
    )
    if match is None:
        raise StateError(
            f"no declared amendment {identifier!r}",
            f"declare it first with `./adlc amend add {ws.slug} --document "
            "<doc> --section <anchor> --current <text> --intended <text>`",
        )
    if not shipped_in:
        raise StateError(
            "a shipped amendment names the amended file:line",
            "run the same command again with --shipped-in <file:line>",
        )
    match["status"] = "shipped"
    match["shipped_in"] = shipped_in
    return [f"shipped {identifier} in {shipped_in}"]


#: The `stops` options, each with the override key it writes: the two holds
#: at the top level, the three finding-decision rules under `finding_decisions`, and the question
#: classes under `questions` — every key a stops entry states, so a feature can
#: tune any of them without editing the shared file.
STOP_OPTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("hold_after", ("hold_after",)),
    ("hold_before", ("hold_before",)),
    ("ask_severity", ("finding_decisions", "ask_severity")),
    ("ask_classes", ("finding_decisions", "ask_classes")),
    (
        "ask_on_defer_or_reject_from",
        ("finding_decisions", "ask_on_defer_or_reject_from"),
    ),
    ("ask_question_classes", ("questions", "ask_classes")),
)


def set_stops(ws: Workspace, instant: str, **changes: Any) -> list[str]:
    """Override this feature's stops entry, and record the override.

    A feature that needs a different stop from the shipped one changes its own
    record rather than the shared file: an edit to `references/stops.yml` would
    reach every other feature running at the same time, and would leave no trace
    of which feature wanted it or why. Every key a stops entry states is
    writable here, because a key the command cannot write is one a feature can
    change only by hand-editing its record or by editing the shared file.
    """
    override: dict[str, Any] = {
        key: dict(value) if isinstance(value, dict) else value
        for key, value in (ws.state.get("stops") or {}).items()
    }
    changed: list[str] = []
    for option, path in STOP_OPTIONS:
        value = changes.get(option)
        if value is None:
            continue
        target = override
        for key in path[:-1]:
            target = target.setdefault(key, {})
        target[path[-1]] = list(value) if isinstance(value, tuple) else value
        changed.append(f"{'.'.join(path)}={target[path[-1]]!r}")
    if not changed:
        raise StateError(
            "an override states what it changes: pass one of "
            + ", ".join(f"--{option.replace('_', '-')}" for option, _ in STOP_OPTIONS),
            "run the same command again with one of them",
        )
    problems = stops.override_problems(override)
    if problems:
        raise StateError(
            "the override is malformed: " + "; ".join(problems),
            "pass stage ids, severities, and decision classes the lifecycle knows",
        )
    ws.state["stops"] = override
    applied = decide(
        ws,
        instant,
        question="stop override",
        decision="; ".join(changed),
        by="user",
        klass="engineering-structural",
        review=_current_review(ws),
    )
    return [f"stop override: {'; '.join(changed)}", *applied]


#: The question every workflow change is recorded under.
WORKFLOW_QUESTION = "workflow"
#: The question each workflow judgment answer is recorded under, by judgment.
JUDGMENT_QUESTIONS: dict[str, str] = {
    "document": "workflow judgment: the deliverable is the specification itself",
    "bookkeeping": "workflow judgment: the change is bookkeeping only",
    "exact-request": "workflow judgment: an exact request that touches nothing "
    "operated by hand",
}
#: The question form that records one direction-check answer; the confirmation
#: reads it to tell an owed check from one already answered.
DIRECTION_CHECK_PREFIX = "direction check:"
#: The question the operator's one confirmation is recorded under.
CONFIRMATION_QUESTION = "confirmation: the complexity and the workflow"
#: The question a risk correction is recorded under.
RISK_QUESTION = "risk class"


def _judgments(
    ws: Workspace,
    instant: str,
    names: tuple[str, ...],
    text: str,
    *,
    subject: str,
) -> tuple[dict[str, bool], list[str]]:
    """Ask each judgment once and record its answer as a default decision.

    A judgment the chooser cannot answer records its fail-safe `no`, naming
    the failure, so a failed judgment never lightens the workflow and the
    record says why the value is what it is.
    """
    from adlc import chooser
    answers: dict[str, bool] = {}
    applied: list[str] = []
    for name in names:
        answer = chooser.judge(
            ws.root,
            name,
            text,
            subject=subject,
            excluded=policy.runners_of(ws.state).excluded,
        )
        if isinstance(answer, chooser.Proposal):
            answers[name] = answer.value == "yes"
            decision = (
                f"{answer.value} — {answer.reason} (the chooser {answer.source}, "
                f"from the {subject})"
            )
        else:
            answers[name] = False
            decision = f"no — the fail-safe default: {answer.reason}"
        if answer.candidate_outcomes:
            decision += "; candidates: " + "; ".join(answer.candidate_outcomes)
        applied += decide(
            ws,
            instant,
            question=JUDGMENT_QUESTIONS[name],
            decision=decision,
            by="default",
            klass=lifecycle.AGENT_CLASS,
        )
    return answers, applied


def _record_facts(ws: Workspace, **judged: bool) -> stops.Facts:
    """The record facts the calculation reads, with the judgments given."""
    return stops.Facts(
        risk=str(ws.state.get("risk") or "unclassified"),
        document=judged.get("document", False),
        bookkeeping=judged.get("bookkeeping", False),
        exact_request=judged.get("exact-request", False),
    )


def _set_part(
    ws: Workspace, instant: str, part: str, value: str, reason: str
) -> list[str]:
    """Write one calculated part and record it as a default decision."""
    current = stops.canonical_workflow(ws.state)
    previous = str(current.get(part) or "")
    current[part] = value
    ws.state["workflow"] = {
        "route": str(current.get("route") or ""),
        "stops": str(current.get("stops") or ""),
    }
    change = (
        f"{part} {value}"
        if previous in ("", value)
        else f"{part} {previous} -> {value}"
    )
    return [
        f"workflow {change} ({reason})",
        *decide(
            ws,
            instant,
            question=WORKFLOW_QUESTION,
            decision=f"{change} — the calculation, {reason}",
            by="default",
            klass=lifecycle.AGENT_CLASS,
            review=_current_review(ws),
        ),
    ]


def _capture_request_snapshot(
    ws: Workspace, args: argparse.Namespace, instant: str
) -> list[str]:
    """Capture `docs/features/<slug>/request.md` mechanically on the initial
    `begin specification` (when absent) without silently resetting an existing
    drift baseline on retries or re-specification."""
    if linear.request_path(ws).is_file():
        return []
    if ws.state.get("task"):
        try:
            path, _ = linear.save_request_snapshot(
                linear.client(), ws, captured_at=instant
            )
            return [f"captured {path.relative_to(ws.root).as_posix()}"]
        except StateError as error:
            return [f"warning: {linear.REQUEST_FILE} not captured ({error})"]
    title = str(getattr(args, "title", "") or "")
    description = str(getattr(args, "description", "") or "")
    path = linear.write_unlinked_request_snapshot(
        ws, title=title, description=description, captured_at=instant
    )
    if path is not None:
        return [f"captured {path.relative_to(ws.root).as_posix()}"]
    return []


def _request_text(ws: Workspace, args: argparse.Namespace) -> str:
    """The request the start-time judgments read: the captured `request.md`
    snapshot when present, else the title, description, and linked issue text."""
    req_path = linear.request_path(ws)
    if req_path.is_file():
        try:
            return req_path.read_text(encoding="utf-8")
        except OSError:
            pass
    parts = [f"Title: {args.title}" if args.title else "", args.description]
    if ws.state.get("task"):
        try:
            parts += linear.read_request(linear.client(), ws)
        except StateError:
            parts.append("(the linked issue could not be read)")
    return "\n".join(part for part in parts if part)


def _repository_workflow(ws: Workspace, instant: str) -> list[str]:
    """Apply repository defaults without granting operator authority."""
    defaults = adlc_config.load_config(ws.root).workflow
    applied: list[str] = []
    for part in ("route", "stops"):
        value = getattr(defaults, part)
        if not value or part in stops.explicit_parts(ws.state):
            continue
        source = f"repository workflow.{part}"
        current = ws.state.get("workflow") or {}
        previous = (
            stops.route_value(current)
            if part == "route"
            else str(current.get(part) or "")
        )
        if part == "stops":
            value = stops.high_risk_stops(
                value,
                str(ws.state.get("risk") or ""),
                allow_unattended=stops.high_risk_unattended_merge(ws.root, ws.state),
            )
            value = stops.stronger_stops(previous or value, value)
        comparison = stops.normalize_route(previous) if part == "route" else previous
        if (
            comparison == stops.normalize_route(value)
            and stops.part_source(ws.state, part) == source
        ):
            continue
        applied += set_workflow(
            ws,
            instant,
            **{"route" if part == "route" else "stops_entry": value},
            by="default",
            source=source,
        )
    return applied


def _workflow_judgments(
    ws: Workspace,
    instant: str,
    *,
    route_needed: bool,
    stops_needed: bool,
    text: str,
    subject: str,
) -> tuple[dict[str, bool], list[str]]:
    """Ask only facts that can still change a workflow part."""
    answers: dict[str, bool] = {}
    applied: list[str] = []

    def ask(name: str) -> None:
        found, notes = _judgments(ws, instant, (name,), text, subject=subject)
        answers.update(found)
        applied.extend(notes)

    if route_needed:
        ask("document")
    if stops_needed or (route_needed and not answers.get("document")):
        ask("bookkeeping")
    if stops_needed and not (
        answers.get("bookkeeping") and ws.state.get("risk") != "high"
    ):
        ask("exact-request")
    return answers, applied


def _promote_high_risk_stops(
    ws: Workspace, instant: str, *, high_risk_transition: bool = False
) -> list[str]:
    if not high_risk_transition and "stops" in stops.explicit_parts(ws.state):
        return []
    previous = str((ws.state.get("workflow") or {}).get("stops") or "")
    risk = str(ws.state.get("risk") or "")
    allow_unattended = stops.high_risk_unattended_merge(ws.root, ws.state)
    promoted = stops.high_risk_stops(
        previous,
        risk,
        allow_unattended=allow_unattended,
    )
    if promoted == previous:
        if (
            high_risk_transition
            and risk == "high"
            and allow_unattended
            and stops.part_source(ws.state, "stops") == "operator"
            and stops.high_risk_stops(previous, risk) != previous
        ):
            return _set_part(
                ws,
                instant,
                "stops",
                previous,
                "unattended high-risk delivery retained on non-default branch; pre-classification operator choice",
            )
        return []
    source = stops.part_source(ws.state, "stops")
    return _set_part(
        ws,
        instant,
        "stops",
        promoted,
        f"a high-risk delivery keeps the merge approval; {source}",
    )


def _start_workflow(ws: Workspace, instant: str, args: argparse.Namespace) -> list[str]:
    """Resolve startup defaults before reading text or asking judgments."""
    applied = _repository_workflow(ws, instant)
    if str((ws.state.get("workflow") or {}).get("stops") or ""):
        return applied + _promote_high_risk_stops(ws, instant)
    answers, notes = _workflow_judgments(
        ws,
        instant,
        route_needed=False,
        stops_needed=True,
        text=_request_text(ws, args),
        subject="request",
    )
    entry, reason = stops.calculate_stops(
        _record_facts(ws, **answers),
        unattended_merge=adlc_config.load_config(ws.root).workflow.unattended_merge,
        high_risk_unattended=stops.high_risk_unattended_merge(ws.root, ws.state),
    )
    return applied + notes + _set_part(ws, instant, "stops", entry, reason)


def _calculate_workflow(
    ws: Workspace, instant: str, route: dict[str, dict[str, Any]],
    *, high_risk_transition: bool = False,
) -> list[str]:
    """Resolve fixed parts, then obtain only their remaining dependencies."""
    applied = _repository_workflow(ws, instant)
    fixed = stops.fixed_parts(ws.state)
    text = ""
    if len(fixed) < 2:
        text = _specification_and_request_text(ws)
    answers, notes = _workflow_judgments(
        ws,
        instant,
        route_needed="route" not in fixed,
        stops_needed="stops" not in fixed,
        text=text,
        subject="specification",
    )
    applied += notes
    calculation = {
        "risk": str(ws.state.get("risk") or "unclassified"),
        "product_rule": route["product_rule"],
        "design_decision": route["design_decision"],
        **{name.replace("-", "_"): value for name, value in answers.items()},
    }
    entry = next(
        row for row in reversed(ws.state["history"]) if row["stage"] == "specification"
    )
    entry.setdefault("workflow_calculation", calculation)
    if "route" not in fixed:
        value, reason = stops.calculate_route(
            stops.calculation_facts(calculation, calculation["risk"])
        )
        applied += _set_part(ws, instant, "route", value, reason)
    if "stops" not in fixed:
        value, reason = stops.calculate_stops(
            _record_facts(ws, **answers),
            unattended_merge=adlc_config.load_config(ws.root).workflow.unattended_merge,
            high_risk_unattended=stops.high_risk_unattended_merge(ws.root, ws.state),
        )
        previous = str((ws.state.get("workflow") or {}).get("stops") or "")
        chosen = stops.stronger_stops(previous or value, value)
        if chosen != value:
            reason += f" gives {value}; retained stronger stops {chosen}"
        applied += _set_part(ws, instant, "stops", chosen, reason)
    applied += _promote_high_risk_stops(
        ws, instant, high_risk_transition=high_risk_transition
    )
    return applied + stops.calculation_lines(ws.state)


def confirmation_owed(record: dict[str, Any]) -> bool:
    """Whether the specification's completion asks the confirmation.

    An answered direction check already put the request, the boundary, the
    risk, and the expected workflow in front of the operator, so the
    calculated values then apply without a second question and the end
    report lists them. The confirmation remains where the stops entry has it
    and no direction check of this specification answered first: an entry
    without the check, or one the completion moved into the check, whose owed
    check the confirmation then carries.
    """
    workflow = stops.effective(record)
    if not workflow.confirmation:
        return False
    return not workflow.direction_check or direction_check_owed(record)


def _latest_completion(record: dict[str, Any]) -> tuple[str, str]:
    """The stage and the finish instant of the latest non-repair completion: a
    history entry, or a resolve pass; `("", "")` before the first."""
    latest, found = -1, ("", "")
    for entry in record.get("history") or []:
        if entry.get("stage") == "implement" and entry.get("repair") is True:
            continue
        if int(entry.get("seq") or 0) > latest:
            latest = int(entry.get("seq") or 0)
            found = (str(entry.get("stage") or ""), str(entry.get("finished") or ""))
        for result in entry.get("resolution") or []:
            if int(result.get("seq") or 0) > latest:
                latest = int(result.get("seq") or 0)
                found = ("resolve", str(result.get("finished") or ""))
    return found


def _answered_since(record: dict[str, Any], prefix: str, since: str) -> bool:
    """Whether an operator's decision whose question starts with `prefix`
    and whose answer is `go` was recorded at or after `since`."""
    return any(
        isinstance(d, dict)
        and d.get("decided_by") == "user"
        and str(d.get("question") or "").startswith(prefix)
        and str(d.get("decision") or "").split(" ", 1)[0] == "go"
        and str(d.get("at") or "") >= since
        for d in record.get("decisions") or []
    )


def confirmation_unanswered(record: dict[str, Any]) -> bool:
    """Whether the latest completion is the specification's, which asked the
    confirmation, and no `confirm` of that specification run answered it.

    The completion marks its entry with `confirmation`, because a direction
    check that the author answers inside the confirmation removes the reason
    that `confirmation_owed` reads; no wait row is opened before the operator
    sees the question."""
    if lifecycle.open_run(record) is not None:
        return False
    entry = _specification_entry(record)
    if entry is None or not entry.get("confirmation"):
        return False
    return not _answered_since(
        record, CONFIRMATION_QUESTION, str(entry.get("started") or "")
    )


def _specification_entry(record: dict[str, Any]) -> dict[str, Any] | None:
    """The latest completion's history entry when it is a specification's."""
    stage, _ = _latest_completion(record)
    if stage != stops.SPECIFICATION:
        return None
    runs = [
        e
        for e in record.get("history") or []
        if isinstance(e, dict) and e.get("stage") == stops.SPECIFICATION
    ]
    return runs[-1] if runs else None


def approval_owed(record: dict[str, Any]) -> bool:
    """Whether the latest completion holds the next stage for the operator's
    approval and no operator's `go` on an approval followed it.

    The confirmation is the stop of a specification completion that asks it,
    so that completion owes no approval, as `_completion_wait` opens none."""
    completed, finished = _latest_completion(record)
    if not completed or lifecycle.open_run(record) is not None:
        return False
    if (_specification_entry(record) or {}).get("confirmation"):
        return False
    successor = workflow_rules.derive_next_stage(record).stage
    if not stops.completion_hold(record, completed=completed, successor=successor):
        return False
    return not any(
        approves_completion(d, completed, finished)
        and str(d.get("decision") or "").split(" ", 1)[0] == "go"
        for d in record.get("decisions") or []
    )


def approves_completion(decision: Any, completed: str, finished: str) -> bool:
    """Whether `decision` is the operator's answer to the approval of the
    completion of `completed` that finished at `finished`. The subject names
    the completed stage (`approval_subject`), so an approval of an earlier
    completion recorded in the same second is another one."""
    question = str(decision.get("question") or "") if isinstance(decision, dict) else ""
    return (
        decision.get("decided_by") == "user"
        and question.startswith("approval: ")
        and f" after {completed}; next: " in question
        and str(decision.get("at") or "") >= finished
    )


def owed_approval_seq(record: dict[str, Any]) -> int:
    """The `seq` of the completion whose approval is owed; 0 when none is.

    It names one approval: a presentation is measured, and a stop is held,
    for that completion's approval only."""
    if not approval_owed(record):
        return 0
    return max(
        [
            int(item.get("seq") or 0)
            for entry in record.get("history") or []
            if not (entry.get("stage") == "implement" and entry.get("repair") is True)
            for item in (entry, *(entry.get("resolution") or []))
        ],
        default=0,
    )


def owed_decision(record: dict[str, Any]) -> str:
    """The decision the lifecycle record expects from the operator now:
    `confirmation`, `approval`, else `question`."""
    if confirmation_unanswered(record):
        return "confirmation"
    if approval_owed(record):
        return "approval"
    return "question"


def direction_check_owed(record: dict[str, Any]) -> bool:
    """Whether the stops entry has the direction check and no operator's
    decision of the latest specification run answered it.

    Derived from the record, never from a printed line, so a restart finds the
    owed check exactly where the completion left it. Only a `user` decision
    answers it: the check is the operator's, and an agent's default under the
    same question would otherwise also skip the confirmation it carries.
    """
    if not stops.effective(record).direction_check:
        return False
    runs = [
        e
        for e in record.get("history") or []
        if isinstance(e, dict) and e.get("stage") == "specification"
    ]
    since = str(runs[-1].get("started") or "") if runs else ""
    return not any(
        isinstance(d, dict)
        and d.get("decided_by") == "user"
        and str(d.get("question") or "").lower().startswith(DIRECTION_CHECK_PREFIX)
        and str(d.get("at") or "") >= since
        for d in record.get("decisions") or []
    )


def _latest_decision(record: dict[str, Any], question: str, prefix: str = "") -> str:
    """The decision text of the latest decision under `question` that starts
    with `prefix`, or ""."""
    for decision in reversed(record.get("decisions") or []):
        if (
            isinstance(decision, dict)
            and decision.get("question") == question
            and str(decision.get("decision") or "").startswith(prefix)
        ):
            return str(decision.get("decision") or "")
    return ""


def confirmation_lines(ws: Workspace) -> list[str]:
    """The three values the operator confirms, each with its reason and effect."""
    record = stops.for_record(ws.state)
    workflow = record.workflow
    complexity = str(ws.state.get("complexity") or "complex")
    waits = [
        label
        for label, present in (
            ("the direction check", workflow.direction_check),
            # The direction check carries the confirmation (`confirmation_owed`).
            (
                "the confirmation",
                workflow.confirmation and not workflow.direction_check,
            ),
            *((f"the {name} approval", True) for name in workflow.approvals),
            ("the trial", record.applies(stops.ACCEPT)),
        )
        if present
    ]
    finding = workflow.finding_decisions
    reserved = [*finding.ask_severity, *finding.ask_classes]
    if finding.ask_on_defer_or_reject_from:
        reserved.append(f"defer/reject from {finding.ask_on_defer_or_reject_from}")
    return [
        f"complexity {complexity} — "
        + (_latest_decision(ws.state, COMPLEXITY_QUESTION) or "recorded")
        + f"; effect: the model and effort of every later stage; correct it with "
        f"`./adlc complexity {ws.slug} <trivial|standard|complex>`",
        f"route {workflow.route} — "
        + (
            _latest_decision(ws.state, WORKFLOW_QUESTION, "route")
            or "the operator's choice"
        )
        + "; effect: the stages that follow are "
        + ", ".join(s for s in record.stages if s != stops.SPECIFICATION)
        + f"; correct it with `./adlc workflow {ws.slug} --route <entry>`",
        f"stops {workflow.stops} — "
        + (
            _latest_decision(ws.state, WORKFLOW_QUESTION, "stops")
            or "the operator's choice"
        )
        + "; effect: the run waits for "
        + (", ".join(waits) or "nothing")
        + "; finding decisions reserved: "
        + (", ".join(reserved) or "none")
        + "; questions that reach the operator: "
        + ", ".join(workflow.ask_question_classes)
        + f"; correct it with `./adlc workflow {ws.slug} --stops <entry>`",
        _recommendation_line(ws),
        *([f"runners: {ws.state['runners']}"] if ws.state.get("runners") else []),
    ]


def confirm(ws: Workspace, instant: str) -> list[str]:
    """Record the operator's one confirmation of the complexity and the workflow.

    `begin` refuses the next stage until it is recorded, so the next stage
    starts at the confirmed values. It refuses while the direction check is
    owed: a run moved into an entry that has the check asks it first, and the
    specification author applies the answers before the confirmation.
    """
    if not confirmation_unanswered(ws.state):
        raise StateError(
            "no confirmation is owed, so there is nothing to confirm",
            f"run `./adlc status {ws.slug}` to see what the feature waits for",
        )
    if direction_check_owed(ws.state):
        raise StateError(
            "the direction check is owed: the stops entry has it and no "
            f"'{DIRECTION_CHECK_PREFIX} …' decision of this specification answered it",
            "ask the operator the direction check in your terminal, record each "
            f"answer with `./adlc decide {ws.slug} --question "
            f"'{DIRECTION_CHECK_PREFIX} <the question>' --decision <the answer> "
            "--by user --class <class>`, apply the answers to the specification, "
            "then confirm",
            "direction-check",
        )
    route, stops_entry = stops.selected(ws.state)
    complexity = str(ws.state.get("complexity") or "complex")
    values = f"complexity {complexity}; route {route}; stops {stops_entry}"
    record = stops.for_record(ws.state)
    # A specification no critic route ends at its own completion, so the
    # confirmation is the one question the operator answers about it.
    approves = stops.SPECIFICATION in record.workflow.approvals and not (
        record.object_critics(stops.SPECIFICATION)
    )
    applied = decide(
        ws,
        instant,
        question=CONFIRMATION_QUESTION
        + ("; approval: approve the specification" if approves else ""),
        decision=f"go — {values}",
        by="user",
        klass="product" if approves else "engineering-structural",
    )
    return [
        *applied,
        f"confirmed {values}" + ("; approved the specification" if approves else ""),
    ]


def set_risk(ws: Workspace, instant: str, risk: str) -> list[str]:
    """Correct the risk class of an active record, and record the correction.

    Only a completion writes the class otherwise, so a class that a later
    stage proves wrong needs a recorded correction. A change to high
    recomputes automatic route from the latest specification's route answers,
    and selects `end-only` in place of pre-classification `no-stops`, so a
    high-risk delivery keeps the merge approval.
    A pre-classification start-only becomes start-and-end, retaining direction agreement.
    An explicit stops choice made while already high remains effective;
    the risk still adds mandatory security critics. Lowering the class of a
    `secured` record is refused until the operator names another route
    entry, because `secured` below high risk would claim security reviews the
    record no longer runs.
    """
    if ws.state.get("status") != "active":
        raise StateError(
            "the risk class of a closed feature is history",
            "reopen the feature with a new specification to change its class",
        )
    previous = str(ws.state.get("risk") or "")
    if risk == previous:
        raise StateError(
            f"the risk class is already {risk}",
            "nothing to do; the record already says what you asked for",
        )
    current = dict(ws.state.get("workflow") or {})
    if risk != "high" and stops.route_value(current) == stops.SECURED:
        raise StateError(
            f"the route entry is {stops.SECURED!r}, which needs risk high",
            f"name another route entry first: `./adlc workflow {ws.slug} "
            "--route <entry>`",
        )
    ws.state["risk"] = risk
    applied = decide(
        ws,
        instant,
        question=RISK_QUESTION,
        decision=f"{previous} -> {risk}",
        by="user",
        klass="engineering-structural",
        review=_current_review(ws),
    )
    applied += _repository_workflow(ws, instant)
    if risk == "high":
        if "route" not in stops.fixed_parts(ws.state):
            calculation = stops.effective_answers(ws.state)
            if not stops.route_facts_available(calculation):
                applied.append(
                    "selected route retained: route judgments are unavailable"
                )
            else:
                entry, reason = stops.calculate_route(
                    stops.calculation_facts(calculation, risk)
                )
                applied += _set_part(ws, instant, "route", entry, reason)
        applied += _promote_high_risk_stops(ws, instant, high_risk_transition=True)
    return [f"risk {previous} -> {risk}", *applied, *stops.calculation_lines(ws.state)]


def design_decision(ws: Workspace, instant: str, named: str) -> list[str]:
    """Record a later stage's answer yes to question 2, and recalculate the route.

    A plan or implement worker whose work shows a design decision that the
    specification answered no records it here, then follows the derived next
    stage. The route requires a plan review only when it includes that stage.
    Only yes is recorded: a later no would remove
    a review that the specification's route already holds. The operator's
    explicit route choice stays effective.
    """
    named = " ".join(named.split())
    if not named:
        raise StateError(
            "a design decision names its thing",
            f"run `./adlc design-decision {ws.slug} '<the design decision>'` "
            "with the sign of question 2 that the work shows "
            "(`references/specification.md`, step 4)",
        )
    saved = stops.latest_calculation(ws.state)
    if saved is None:
        raise StateError(
            "the latest specification has no saved route answers, so no answer "
            "can change",
            "ask the operator one `engineering-structural` question: which "
            "route entry the feature runs; record the answer with "
            f"`./adlc workflow {ws.slug} --route <entry>`",
            "question",
        )
    applied = decide(
        ws,
        instant,
        question=stops.DESIGN_DECISION_QUESTION,
        decision=stops.DESIGN_DECISION_ANSWER + named,
        by="agent",
        klass=lifecycle.AGENT_CLASS,
        review=_current_review(ws),
    )
    applied += _repository_workflow(ws, instant)
    if "route" in stops.fixed_parts(ws.state) or not stops.route_facts_available(saved):
        applied.append(
            "selected route retained: fixed selection or unavailable judgments"
        )
    else:
        calculated, reason = stops.calculate_route(
            replace(
                stops.calculation_facts(
                    saved, str(ws.state.get("risk") or "unclassified")
                ),
                design_decision=True,
            )
        )
        current = stops.normalize_route(
            stops.route_value(ws.state.get("workflow") or {})
        )
        if calculated != current:
            applied += _set_part(ws, instant, "route", calculated, reason)
    return [*applied, *stops.calculation_lines(ws.state)]


def set_workflow(
    ws: Workspace,
    instant: str,
    *,
    route: str = "",
    stops_entry: str = "",
    by: str = "user",
    source: str = "",
) -> list[str]:
    """Change this feature's route entry, stops entry, or both, and record it.

    Each named entry is loaded first, so an unknown name or malformed entry
    data is refused before anything is written, and never replaced by another
    one. `secured` is refused at classified low or medium risk, because the class adds the
    security reviews it stands for; another stops entry on a `secured` record
    is the operator's recorded decision, so it is accepted. `source` names
    where an imported choice came from; it follows the change after a `;`,
    which `stops.explicit_parts` ignores.
    """
    if not route and not stops_entry:
        raise StateError(
            "a workflow change names what it changes: pass --route, --stops, or both",
            "run the same command again with one of them",
        )
    current = ws.state.get("workflow") or {}
    wanted = {
        "route": route or stops.route_value(current),
        "stops": stops_entry or str(current.get("stops") or ""),
    }
    stops.load(*stops.selected({"workflow": wanted}))
    problems = stops.workflow_problems({**ws.state, "workflow": wanted})
    if problems:
        hint = "correct the workflow or risk class before retrying"
        if stops.secured_refusal(ws.state.get("risk")) in problems:
            hint += f"; run `./adlc risk {ws.slug} high` first when the feature is high risk"
        raise StateError(
            "; ".join(problems),
            hint,
        )
    candidate = {**deepcopy(ws.state), "workflow": dict(wanted)}
    # Preserve the legacy policy from the requested stops, before replacing
    # the literal route that supplies its severity addition.
    if stops.route_value(current) == stops.SECURED:
        candidate["workflow"]["route"] = stops.SECURED
        stops.canonical_workflow(candidate)
        candidate["workflow"]["route"] = wanted["route"]
    wanted = stops.canonical_workflow(candidate)
    if candidate.get("stops"):
        ws.state["stops"] = candidate["stops"]
    changed = [
        f"{part} {current.get(part) or '(unset)'} -> {wanted[part]}"
        for part in ("route", "stops")
        if wanted[part] != str(current.get(part) or "")
    ]
    newly_explicit = [
        f"{part} {wanted[part]} ({'explicit' if by == 'user' else 'default'} selection)"
        for part, selected in (("route", route), ("stops", stops_entry))
        if selected
        and wanted[part] == str(current.get(part) or "")
        and (
            (by == "user" and stops.part_source(ws.state, part) != "operator")
            or (
                by == "default"
                and source
                and stops.part_source(ws.state, part) != source
            )
        )
    ]
    changed += newly_explicit
    if not changed:
        raise StateError(
            f"the workflow is already route {wanted['route']}, stops {wanted['stops']}",
            "nothing to do; the record already says what you asked for",
        )
    ws.state["workflow"] = wanted
    applied = decide(
        ws,
        instant,
        question=WORKFLOW_QUESTION,
        decision="; ".join([*changed, *([source] if source else [])]),
        by=by,
        klass="engineering-structural",
        review=_current_review(ws),
    )
    return [
        f"workflow {'; '.join(changed)}",
        *applied,
    ]


def add_read_point(ws: Workspace, instant: str) -> list[str]:
    """Stop before the derived next stage with nothing to approve, and record it."""
    following = workflow_rules.derive_next_stage(ws.state)
    if not following.stage:
        raise StateError(
            f"the feature has no next stage ({following.text}), so there is "
            "nothing to stop before",
            "nothing to do",
        )
    override = {
        key: list(value) if isinstance(value, list) else value
        for key, value in (ws.state.get("stops") or {}).items()
    }
    before = list(override.get("hold_before") or [])
    if following.stage in before:
        raise StateError(
            f"a read point before {following.stage} is already set",
            "nothing to do; the record already says what you asked for",
        )
    override["hold_before"] = [*before, following.stage]
    ws.state["stops"] = override
    applied = decide(
        ws,
        instant,
        question="read point",
        decision=f"before {following.stage}",
        by="user",
        klass="engineering-structural",
        review=_current_review(ws),
    )
    return [f"read point before {following.stage}: nothing to approve", *applied]


def _latest_operator_hold(record: dict[str, Any]) -> dict[str, Any] | None:
    return next(
        (
            d
            for d in reversed(record.get("decisions") or [])
            if isinstance(d, dict) and d.get("question") == OPERATOR_HOLD_QUESTION
        ),
        None,
    )


def active_operator_hold(record: dict[str, Any]) -> dict[str, Any] | None:
    """The decision of the operator's active hold; `None` after its release
    and before the first hold."""
    latest = _latest_operator_hold(record)
    if latest and str(latest.get("decision") or "").startswith("hold" + _RECORDED_BY):
        return latest
    return None


def operator_hold_source(decision: dict[str, Any]) -> tuple[str, str]:
    """The instant of a hold or release decision, in the operator's time zone,
    and the agent that recorded it."""
    return (
        timeline._display_instant(str(decision.get("at"))),
        str(decision.get("decision") or "").partition(_RECORDED_BY)[2],
    )


def operator_hold(ws: Workspace, instant: str, *, release: bool, by: str) -> list[str]:
    """Record the operator's hold of the feature, or its release, as a
    decision of the operator that `by` recorded.

    A running stage does not refuse the command, because the hold stops no
    stage: it only keeps the coordinator from starting the next one.
    """
    latest = _latest_operator_hold(ws.state)
    active = active_operator_hold(ws.state)
    if release == (active is None):
        if active is not None:
            since, who = operator_hold_source(active)
            current = (
                f"the operator hold is active since {since}, recorded by the {who}"
            )
        elif latest is not None:
            since, who = operator_hold_source(latest)
            current = (
                f"no operator hold is active; the last one was released at {since}, "
                f"recorded by the {who}"
            )
        else:
            current = "no operator hold is active; none was recorded"
        raise StateError(current, "nothing to do")
    applied = decide(
        ws,
        instant,
        question=OPERATOR_HOLD_QUESTION,
        decision=("release" if release else "hold") + _RECORDED_BY + by,
        by="user",
        klass="engineering-structural",
        review=_current_review(ws),
    )
    if active is None:
        return ["the operator holds the feature", *applied]
    # `p4-explicit-waits`: only a wait that the feature really waited on. A
    # stage that runs keeps its active time, and the time before the latest
    # completion was that stage's own.
    if lifecycle.open_run(ws.state) is None:
        started = max(str(active.get("at")), _latest_completion(ws.state)[1])
        if started < instant:
            _append_wait(ws, started, "hold")
            ws.state["execution"][-1]["ended"] = instant
    return ["released the operator hold", *applied]


def _committed_history_holds(ws: Workspace) -> bool:
    """Whether the record at `HEAD` holds every history entry of the working
    record, so a commit of the record carries no completion without the
    deliverable and the trailer of its stage."""
    relative = ws.path.relative_to(ws.root).as_posix()
    shown = subprocess.run(
        ["git", "show", f"HEAD:{relative}"],
        cwd=ws.root,
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        committed = (
            workspace.parse_yaml(shown.stdout) if shown.returncode == 0 else None
        )
    except yaml.YAMLError:
        return False
    history = (committed or {}).get("history") or []
    return all(entry in history for entry in ws.state.get("history") or [])


def commit_operator_hold(ws: Workspace, *, release: bool) -> list[str]:
    """Commit the record after a hold or a release, when no stage owns the
    uncommitted record.

    The coordinator refuses to accept a completion while the workspace has
    uncommitted files, so the command commits its own change. It selects only
    the record and the timeline, because the author who works with the
    operator can have a half-edited document in the workspace. A running or
    uncommitted stage's own commit carries the decision with the stage.
    """
    from adlc import commit as commit_operation
    kind = "release" if release else "hold"
    if lifecycle.open_run(ws.state) is not None or not _committed_history_holds(ws):
        return [f"not committed: the running stage's `./adlc commit` takes the {kind}"]
    directory = workspace.relative_workspace_dir(ws.root, ws.slug)
    selection = [
        (directory / name).as_posix()
        for name in (workspace.STATE_FILE, timeline.TIMELINE_FILE)
    ]
    try:
        result = commit_operation.commit_paths(
            ws.root,
            selection,
            f"coordination({ws.slug}): record the operator {kind}",
            trailers=commit_operation.feature_trailers(ws, selection),
        )
    except StateError as error:
        print(state.refusal(error), file=sys.stderr)
        return [
            f"the {kind} is saved and not committed; the next `./adlc commit` takes it"
        ]
    return [f"committed the {kind} as {result.commit[:9]}"]


def retain_operator_hold(ws: Workspace, snapshot: dict[str, Any]) -> None:
    """Record again each hold or release of a reset's saved snapshot that the
    restored record lacks, because only the operator ends a hold.

    The copy keeps the original instant, stage, and review under a new id: the
    stage of the restored record can differ, and `decide` would refuse a
    decision that a resolve cycle took outside any review.
    """

    def key(decision: dict[str, Any]) -> tuple[str, str]:
        return str(decision.get("at")), str(decision.get("decision"))

    held = {
        key(d)
        for d in ws.state.get("decisions") or []
        if d.get("question") == OPERATOR_HOLD_QUESTION
    }
    for decision in snapshot.get("decisions") or []:
        if (
            decision.get("question") == OPERATOR_HOLD_QUESTION
            and key(decision) not in held
        ):
            ws.state.setdefault("decisions", []).append(
                {**decision, "id": state.next_id(ws.state, "D")}
            )


def set_runners(
    ws: Workspace,
    instant: str,
    *,
    build: str | None = None,
    review: tuple[str, ...] | None = None,
    spec_model: str | None = None,
    spec_effort: str | None = None,
    plan_model: str | None = None,
    plan_effort: str | None = None,
    review_model: str | None = None,
    review_effort: str | None = None,
    review_reason: str | None = None,
    clear_review_model: bool = False,
    light_model: str | None = None,
    light_effort: str | None = None,
    specification: policy.ModelSelection | None = None,
    stage: str | None = None,
    harness: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    clear_stage: bool = False,
    coordinator: str | None = None,
    coordinator_model: str | None = None,
    coordinator_effort: str | None = None,
    source: str = "operator runners command",
    by: str = "user",
) -> list[str]:
    """Override this feature's harnesses, and record the override.

    The policy file is shared by every feature; a feature that wants another
    build harness or another reviewer list changes its own record, so the
    choice survives a driver restart and a manual session reads the same one.
    `specification` is a selection already resolved from a judged need: it is
    written as it is, because resolving its model again would take the
    operator's default effort and state no need.
    """
    table = policy.load(ws.root)
    stage_form = stage is not None
    if stage_form:
        if (
            stage not in workflow_rules.STAGE_IDS
            or any(
                value is not None
                for value in (
                    build,
                    review,
                    spec_model,
                    spec_effort,
                    plan_model,
                    plan_effort,
                    review_model,
                    review_effort,
                    light_model,
                    light_effort,
                    specification,
                    coordinator,
                    coordinator_model,
                    coordinator_effort,
                )
            )
            or clear_review_model
        ):
            raise StateError(
                "a stage selection needs an executable stage and cannot mix class options",
                "pass --stage with --harness, --model, --effort, or --clear-stage",
            )
        if clear_stage and any(
            value is not None for value in (harness, model, effort, review_reason)
        ):
            raise StateError(
                "clear-stage conflicts with a stage selection",
                "pass only --stage and --clear-stage",
            )
        if review_reason is not None and stage not in workflow_rules.CRITIC_STAGES:
            raise StateError(
                "review-reason belongs to a critic stage",
                "omit --review-reason for an author",
            )
    elif clear_stage or any(value is not None for value in (harness, model, effort)):
        raise StateError(
            "stage model options require --stage", "name the executable stage"
        )
    override: dict[str, Any] = dict(ws.state.get("runners") or {})
    changed: list[str] = []
    if build is not None:
        if build not in table.author_harnesses:
            raise StateError(
                f"{build!r} is not a policy build harness",
                f"pass --build with one of {list(table.author_harnesses)}",
            )
        override["build"] = build
        if build in (override.get("excluded") or []):
            override["excluded"] = [
                tool for tool in override["excluded"] if tool != build
            ]
        changed.append(f"build={build!r}")
    if review is not None:
        override["review"] = list(review)
        changed.append(f"review={list(review)!r}")
    current = policy.runners_of(ws.state)
    current_stage = str(ws.state.get("stage") or "")
    critic_stage = (
        stage
        if stage in workflow_rules.CRITIC_STAGES
        else current_stage
        if current_stage in workflow_rules.CRITIC_STAGES
        else workflow_rules.derive_next_stage(ws.state).stage
    )
    critic_class = stage_selection.STAGE_CLASSES.get(critic_stage, "review")
    if critic_class not in ("spec-review", "plan-review"):
        critic_class = "review"
    if clear_review_model:
        if (
            review_model is not None
            or review_effort is not None
            or review_reason is not None
        ):
            raise StateError(
                "clear-review-model conflicts with a review selection",
                "pass only the reset option",
            )
        override.pop("review_model", None)
        changed.append("review_model cleared")
    if clear_stage:
        stages = dict(override.get("stages") or {})
        stages.pop(stage, None)
        override["stages"] = stages
        changed.append(f"stage {stage} cleared")
    if review_reason is not None and (
        not review_reason.strip() or "\0" in review_reason
    ):
        raise StateError(
            "review-reason must be non-empty text without NUL bytes",
            "state the unresolved reasoning need",
        )
    if (
        review_reason is not None
        and review_model is None
        and review_effort is None
        and not stage_form
    ):
        raise StateError(
            "review-reason needs a review selection",
            "pass --review-model or --review-effort",
        )
    selections = (
        (
            ("specification", spec_model, spec_effort, current.specification),
            ("plan", plan_model, plan_effort, current.plan),
            ("light", light_model, light_effort, current.light),
            ("review_model", review_model, review_effort, current.review_model),
        )
        if not stage_form
        else ((f"stages.{stage}", model, effort, current.stages.get(stage)),)
        if not clear_stage
        else ()
    )
    for name, model, effort, existing in selections:
        if model is None and effort is None:
            continue
        selection = policy.resolve_model_selection(
            table,
            model=model,
            effort=effort,
            stage_class=(
                "specification"
                if stage == "specification"
                else stage_selection.STAGE_CLASSES.get(stage, "build")
            )
            if stage_form
            else critic_class
            if name == "review_model"
            else name,
            complexity=(
                "complex" if name == "specification" else policy.complexity_of(ws.state)
            ),
            existing=existing,
            harness=harness if stage_form else None,
            tie_harnesses=(
                tuple(override.get("review") or table.reviewers)
                if stage in workflow_rules.CRITIC_STAGES
                else table.build_harness
                if stage_form
                else tuple(
                    tool
                    for tool in table.build_harness
                    if tool not in (override.get("excluded") or [])
                )
                if name == "plan"
                else (
                    table.build_harness
                    if name == "specification"
                    else (
                        tuple(override.get("review") or table.reviewers)
                        if name == "review_model"
                        else ()
                    )
                )
            ),
        )
        if name == "review_model" or stage in workflow_rules.CRITIC_STAGES:
            harness = table.harness(selection.tool)
            default = table.candidate(
                selection.tool, critic_class, policy.complexity_of(ws.state)
            )
            if (
                harness
                and default
                and table.provider_of(selection.tool, selection.model)
                == table.provider_of(selection.tool, default.model)
                != policy.UNKNOWN
                and (
                    harness.model_rank(selection.model)
                    > harness.model_rank(default.model)
                    or harness.effort_rank(selection.effort)
                    > harness.effort_rank(default.effort)
                )
                and not review_reason
            ):
                raise StateError(
                    "a stronger critic selection needs --review-reason",
                    "name the unresolved reasoning need",
                )
        if name == "specification":
            # An explicit model or effort is the operator's selection; it
            # states no need, so it also replaces a judged one.
            selection = replace(selection, source="operator")
        saved = policy.selection_record(selection)
        if stage_form:
            override["stages"] = {**(override.get("stages") or {}), stage: saved}
        else:
            override[name] = saved
        changed.append(f"{name}={saved!r}")
    if review_reason:
        changed.append(f"review reason: {review_reason.strip()}")
    if specification is not None:
        override["specification"] = policy.selection_record(specification)
        changed.append(f"specification={override['specification']!r}")
    if any(
        value is not None
        for value in (coordinator, coordinator_model, coordinator_effort)
    ):
        chosen = policy.coordinator_choice(
            table, coordinator or "", coordinator_model or "", coordinator_effort or ""
        )
        override["coordinator"] = asdict(chosen)
        changed.append(f"coordinator={override['coordinator']!r}")
    if not changed:
        raise StateError(
            "an override states what it changes: pass --build, --review, --spec-model, --plan-model, --light-model, or --coordinator",
            "run the same command again with one of them",
        )
    problems = policy.runners_problems(override)
    for tool in [override.get("build"), *(override.get("review") or [])]:
        if (
            isinstance(tool, str)
            and tool in execution.TOOLS
            and tool not in table.harnesses
        ):
            problems.append(f"{tool!r} is not a harness in {policy.POLICY_PATH}")
    if problems:
        raise StateError(
            "the override is malformed: " + "; ".join(problems),
            f"pass harness ids from {policy.POLICY_PATH}",
        )
    ws.state["runners"] = override
    applied = decide(
        ws,
        instant,
        question="runner override",
        decision="; ".join(changed) + f"; source: {source}",
        by=by,
        klass="engineering-local" if by == "agent" else "engineering-structural",
        review=_current_review(ws),
    )
    return [f"runner override: {'; '.join(changed)}", *applied]


#: The question every complexity choice is recorded under, so a correction
#: can tell a value the operator stated from one a chooser or a default wrote.
COMPLEXITY_QUESTION = "feature complexity"


def _complexity_stated(ws: Workspace) -> bool:
    """Whether the latest complexity decision is the operator's own."""
    recorded = [
        d
        for d in ws.state.get("decisions") or []
        if isinstance(d, dict) and d.get("question") == COMPLEXITY_QUESTION
    ]
    return bool(recorded) and recorded[-1].get("decided_by") == "user"


def set_complexity(ws: Workspace, instant: str, value: str) -> list[str]:
    """Set or confirm this feature's complexity, and record the operator's choice.

    The value selects the model and effort of every later stage, so the
    operator states it: a correction of a chooser's proposal or of the default,
    and a confirmation that turns either into the operator's own decision. A
    value the operator already stated is refused as a repeat.
    """
    if value not in policy.COMPLEXITY_ORDER:
        raise StateError(
            f"complexity {value!r} is not one of {policy.COMPLEXITY_ORDER}",
            f"pass one of {policy.COMPLEXITY_ORDER}",
        )
    previous = str(ws.state.get("complexity") or "")
    if previous == value and _complexity_stated(ws):
        raise StateError(
            f"the complexity is already {value}",
            "nothing to do; the record already says what you asked for",
        )
    ws.state["complexity"] = value
    change = (
        f"confirmed: {value}"
        if previous == value
        else f"{previous or 'unstated (complex)'} -> {value}"
    )
    applied = decide(
        ws,
        instant,
        question=COMPLEXITY_QUESTION,
        decision=change,
        by="user",
        klass="engineering-structural",
        review=_current_review(ws),
    )
    return [f"complexity {change}", *applied]


def link(ws: Workspace, instant: str, url: str) -> list[str]:
    """Point an active workspace at its Linear issue, at any moment.

    `begin` sets `task` only at a feature's first stage, so a feature already
    past it had no way to gain an issue: the file-tool hook denies a hand edit
    of the record, and rightly, because that edit would skip the validation
    boundary and the timeline. It reports a replaced value, because a silent
    replacement would point every later Linear write at another issue with
    nothing in the output to show it. The worktree's own link is Orca's, and
    every write compares the two.
    """
    if ws.state.get("status") != "active":
        raise StateError(
            f"the workspace is {ws.state.get('status')!r}, and only an active "
            "feature takes a link",
            "leave the closed record as it is",
        )
    if not linear.URL.match(url):
        raise StateError(
            f"{url!r} is not a Linear issue URL of the one accepted form",
            "pass exactly https://linear.app/<workspace>/issue/<KEY-n>[/<title>]",
        )
    previous = str(ws.state.get("task") or "")
    if previous == url:
        # The record stands; the issue is named again, which writes only a
        # part that is missing.
        return [f"the feature is already linked to {url}"]
    ws.state["task"] = url
    return [f"linked {url}, replacing {previous}"] if previous else [f"linked {url}"]


def _current_review(ws: Workspace) -> str:
    """A decision taken during a resolve cycle must name a review it covered."""
    if current_stage(ws) != "resolve":
        return ""
    run = lifecycle.open_run(ws.state)
    if run and isinstance(run.get("reviews"), list) and run["reviews"]:
        return str(run["reviews"][0])
    covered = [str(entry["review"]) for entry in workflow_rules.open_reviews(ws.state)]
    if covered:
        return covered[0]
    for entry in reversed(ws.state.get("history") or []):
        if isinstance(entry, dict) and entry.get("review"):
            return str(entry["review"])
    return ""


def status(ws: Workspace) -> str:
    """The local report: state, derived openness, and where the time went.

    It reads the workspace and, for a closed feature, the merge commit in
    git. The linked Linear issue is reported from the record, never read:
    `status` answers the same with Orca stopped, and `./adlc task read` is the
    one command that reads the issue.
    """
    parsed = ws.state
    lines = [
        f"{ws.slug}: {parsed.get('title') or '(no title)'}",
        f"  stage {parsed.get('stage')} · risk {parsed.get('risk')} · "
        f"{stops.label(parsed)} · status {parsed.get('status')}",
        f"  next: {_next_text(ws)}",
        # A record `validate` refuses is still reported as it is, so a malformed
        # workflow or override names itself here instead of replacing the whole
        # report with a refusal the operator cannot act on.
        *("  " + line for line in _workflow_lines(ws)),
        "  " + _recommendation_line(ws),
    ]
    try:
        lines.append(
            f"  destination: origin/{workspace.selected_branch_name(ws.root, parsed)}"
        )
    except ValueError as error:
        lines.append(f"  destination: unresolved ({error})")
    lines.extend(spending.status_lines(parsed))
    run = lifecycle.open_run(parsed)
    if run is not None:
        lines.append(f"  run in progress: {run.get('stage')} on {run.get('tool')}")
    hold = active_operator_hold(parsed)
    if hold is not None:
        since, who = operator_hold_source(hold)
        lines.append(
            f"  operator hold: since {since}, recorded by the {who}; nothing new "
            "starts until the operator's release"
        )
    try:
        dhold = delivery_hold.read(ws.root, ws.slug)
    except StateError as error:
        lines.append(f"  delivery hold: unreadable ({error})")
    else:
        if dhold is not None:
            since = timeline._display_instant(str(dhold["since"]))
            suffix = f" ({dhold['reason']})" if dhold["reason"] else ""
            lines.append(
                f"  delivery hold: active since {since}{suffix}; delivery paused "
                "until the delivery manager releases it "
                f"(`./adlc delivery-hold {ws.slug} --status`)"
            )

    opened = workflow_rules.open_reviews(parsed)
    lines.append("")
    lines.append(
        "Open reviews: "
        + (
            ", ".join(f"{e['stage']} ({e['review']})" for e in opened)
            if opened
            else "none"
        )
    )
    lines.extend(timeline.phases_lines(workflow_rules.coverage(parsed)))
    for phase in workflow_rules.coverage(parsed).pending:
        answer, action = documents.phase_answer(parsed, phase)
        if action == "block":
            lines.append(
                f"  {phase}: blocked by {answer.get('id')}: {answer.get('decision')}"
            )
    recorded = [
        f"{entry.get('stage')} {entry.get('simplicity')}"
        for entry in parsed.get("history") or []
        if isinstance(entry, dict) and entry.get("simplicity")
    ]
    if recorded:
        lines.append("Simplicity: " + ", ".join(recorded))

    lines.append("")
    lines.append("Documents:")
    for key, value in (parsed.get("documents") or {}).items():
        lines.append(f"  {key}: {value or '(unset)'}")
    pending = [
        a
        for a in parsed.get("spec_amendments") or []
        if isinstance(a, dict) and a.get("status") != "shipped"
    ]
    lines.append(
        f"Amendments: {len(parsed.get('spec_amendments') or [])} declared, "
        f"{len(pending)} pending"
    )
    lines.append(f"Decisions: {len(parsed.get('decisions') or [])}")
    questions = parsed.get("open_questions") or []
    lines.append(f"Open questions: {len(questions)}")
    for question in questions:
        if isinstance(question, dict):
            lines.append(f"  {question.get('id')}: {question.get('question')}")

    task = parsed.get("task") or ""
    lines.append("")
    lines.append(
        f"Linear: linked ({task})" if task else linear.missing_notice(parsed, ws.slug)
    )
    lines.append("")
    lines.append(timeline.execution_line(execution.summarize(parsed)))
    # Imported here, not at module scope: `retrospective` imports this module.
    from adlc import retrospective

    measured = kpi.compute(parsed, kpi.collect(ws.root, parsed, ws.directory))
    lines.append(timeline.debugging_line(measured))
    lines.append(
        timeline.after_close_line(
            measured, retrospective.close_to_merge(ws.root, parsed)
        )
    )
    return "\n".join(lines)


def kpi_report(root: Path, slug: str) -> str:
    """One feature's KPI block, the same text the timeline carries."""
    ws = state.load(root, slug)
    return "\n".join(
        timeline.kpi_lines(ws.state, kpi.collect(root, ws.state, ws.path.parent))
    ).strip()


def kpi_rollup(root: Path) -> str:
    """One row per feature, oldest first, so a trend is visible at all.

    A per-feature block answers what one feature cost; only the comparison says
    whether the process is getting cheaper, and nobody opens 24 timelines to
    find out.
    """
    rows: list[tuple[str, str]] = []
    for path in workspace.state_paths(root):
        try:
            parsed = timeline.load_state(path)
        except Exception:  # pragma: no cover - a malformed record is skipped
            continue
        if parsed is None or not execution.is_live(parsed):
            continue
        measured = kpi.compute(parsed, kpi.collect(root, parsed, path.parent))
        rows.append(
            (
                str(parsed.get("created") or ""),
                f"| {measured.slug} | {parsed.get('status')} | "
                f"{sum(measured.stops.values())} | "
                f"{measured.stops.get('approval', 0)} | "
                f"{measured.stops.get('model-switch', 0)} | "
                f"{measured.stops.get('finding-decisions', 0)} | "
                f"{measured.stops.get('question', 0)} | "
                f"{measured.stops.get('acceptance', 0)} | "
                f"{execution.format_duration(measured.elapsed)}"
                f"{' so far' if measured.ongoing else ''} | "
                f"{execution.format_duration(measured.active)} | "
                f"{execution.format_duration(measured.human_wait)} | "
                f"{measured.rejected} |",
            )
        )
    body = [line for _, line in sorted(rows)]
    return "\n".join(
        [
            "| Feature | Status | Stops | Approval | Switch | Findings | Question | "
            "Acceptance | Start to close | Active | Human wait | Rejected |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            *body,
        ]
    )


def _recommendation_line(ws: Workspace) -> str:
    """The harness the policy names for the derived next stage."""
    from adlc import brief
    try:
        from adlc import coordination

        table = policy.load(ws.root)
        following = _effective_next_stage(ws)
        extra_producers = coordination.delivery_repair_producers(
            ws, table, stage=following.stage
        )
        selection = stage_selection.select_stage(
            table,
            ws.state,
            following.stage,
            phases=following.phases,
            reviews=following.reviews,
            review_text=(
                brief.read_reviews(ws.root, ws.state, following.reviews)
                if following.stage == "resolve"
                else None
            ),
            extra_producers=extra_producers,
        )
    except StateError as error:
        return f"Recommended: unreadable — {error.args[0]}"
    return (
        selection.line()
        if selection is not None
        else (
            "Recommended: held — "
            + stage_selection.selection_hold_reason(
                table,
                ws.state,
                following.stage,
                phases=following.phases,
                extra_producers=extra_producers,
            )
            if following.stage
            else "Recommended: nothing; no next stage"
        )
    )


def _next_text(ws: Workspace) -> str:
    try:
        return _effective_next_stage(ws).text
    except StateError as error:
        return f"unreadable — {error.args[0]}"


def _workflow_lines(ws: Workspace) -> list[str]:
    try:
        return stops.render_lines(ws.state, root=ws.root)
    except StateError as error:
        return [f"Workflow: unreadable — {error.args[0]}"]


def _open_row(rows: list[Any], kind: str) -> dict[str, Any] | None:
    for row in rows:
        if (
            isinstance(row, dict)
            and row.get("kind") == kind
            and row.get("ended") is None
        ):
            return row
    return None


# --- reporting -----------------------------------------------------------------


def completion_command(
    ws: Workspace,
    stage: str,
    *,
    tool: str,
    model: str,
    provider: str,
    effort: str,
    target: brief.Target,
    repair: bool = False,
) -> str:
    """The exact next command, or the refusal that names the phase that owns it.

    A brief that printed an executable line for a completion the CLI cannot
    write would send the agent into a refusal it did not expect; naming the
    owning phase is the honest answer.
    """
    from adlc import brief
    audit = f"--tool {tool}"
    if stage == "resolve":
        run = lifecycle.open_run(ws.state)
        persisted = (
            [str(r) for r in run["reviews"] if str(r)]
            if run
            and run.get("stage") == "resolve"
            and isinstance(run.get("reviews"), list)
            else []
        )
        targeted = list(_identifiers(target.text)) if not target.derived else []
        opened = (
            persisted
            or targeted
            or [str(e["review"]) for e in workflow_rules.open_reviews(ws.state)]
        )
        parts = [
            f"./adlc resolve-pass {ws.slug}",
            f"--reviews {','.join(opened) or '<review paths>'}",
            "--outcome all-closed|revised|partial|record",
            "--summary <one line>",
            audit,
        ]
        return " ".join(parts)
    parts = [
        f"./adlc finish {ws.slug}",
        "--verdict <verdict>",
        "--notes <one line>",
        audit,
    ]
    prefix = ws.prefix
    if stage == "specification":
        parts.append("--risk low|medium|high")
        parts.append(f"--document feature_spec={prefix}/spec.md")
    if stage == "plan":
        parts.append(f"--document plan={prefix}/plan.md")
    if stage == "implement":
        parts.append(f"--document operator_note={prefix}/operator-note.md")
    if stage == "plan-security-review":
        parts.append(f"--document threat_model={prefix}/threat-model.md")
    run = lifecycle.open_run(ws.state)
    is_repair = stage == "implement" and (
        repair or bool((run or {}).get("repair") is True)
    )
    if stage in PHASED_STAGES and not is_repair and not (
        ws.state.get("execution_mode") == "lead" and not lifecycle.has_inventory(ws.state)
        and not (run or {}).get("phases") and not target.phases
    ):
        persisted = tuple(str(p) for p in (run or {}).get("phases") or ())
        phases = (
            brief.implementation_phase_ids(ws, target)
            if stage == "implement"
            else persisted or target.phases
        )
        parts.append(f"--phases {','.join(phases) or '<phase ids>'}")
    if stage in workflow_rules.REVIEW_STAGES:
        path = documents.review_path(
            ws.state,
            ws.slug,
            stage,
            target.phases,
            workspace_prefix=prefix,
        )
        parts.append(f"--review {path}")
    command = " ".join(parts)
    if is_repair:
        command += (
            "\n  (repair run: omit --phases; --verdict done requires a passing "
            "derived --debug run; --verdict failed keeps the repair pending)"
        )
    elif stage == "implement" and lifecycle.has_inventory(ws.state):
        command += (
            "\n  (only --verdict done satisfies an inventory obligation; "
            "done claims need their closed phase row; failed keeps the phase "
            "pending; a pre-start blocked target needs its blocking answer)"
        )
    return command


def validate_all(root: Path, *, slug: str = "", feature: str = "") -> list[str]:
    """Validate records and refresh eligible active output under exclusive locks."""
    found: list[str] = []
    paths = workspace.state_paths(root)
    for name in sorted({path.parent.name for path in paths}):
        if slug and name != slug:
            continue
        duplicate = workspace.duplicate_workspace_problem(root, name)
        if duplicate:
            found.append(f"{name}: {duplicate}")
    for path in paths:
        if slug and path.parent.name != slug:
            continue
        name = path.parent.name
        try:
            with state.record_lock(path.parent):
                parsed = workspace.read_yaml(path)
                if not isinstance(parsed, dict):
                    found.append(
                        f"{name}: {state.unreadable_record(TypeError('not a map'))}"
                    )
                    continue
                if not execution.is_live(parsed):
                    continue
                ws = Workspace(root=root, slug=name, path=path, state=parsed)
                if parsed.get("status") == "closed":
                    found += [f"{name}: {problem}" for problem in state.problems(ws)]
                else:
                    item = timeline.check_locked(root, path, parsed)
                    found += [
                        f"{name}: {problem}"
                        for problem in timeline.check_problems(item)
                    ]
        except Exception as error:  # noqa: BLE001 - record and filesystem boundary
            found.append(f"{name}: {state.unreadable_record(error)}")
    if feature or not slug:
        record = state.load(root, feature).state if feature else None
        found += _duplicate_decision_numbers(root, feature=record)
    return list(dict.fromkeys(found))


def _duplicate_decision_numbers(
    root: Path, *, feature: dict[str, Any] | None = None
) -> list[str]:
    """One problem for each decision number that names more than one file,
    here or between a new file here and the default branch on origin.

    A reference by number must name one decision, and parallel feature branches
    that each took the next free number once gave twelve numbers two files.
    A file this branch adds is also checked against the last fetched default
    branch, so a number another feature merged first shows at the commit that
    takes it, not when the merge candidate's validation stops the delivery.
    """
    decisions_rel = workspace.decisions_dir(root)
    if decisions_rel is None:
        return []
    decisions_label = decisions_rel.as_posix()
    files: dict[int, list[str]] = {}
    for path in sorted((root / decisions_rel).glob("*-*.md")):
        number = path.name.partition("-")[0]
        if number.isdecimal():
            files.setdefault(int(number), []).append(path.name)
    problems = [
        f"{decisions_label}: number {number:03d} names {len(names)} files "
        f"({', '.join(names)}); the later file takes the next free number, "
        f"as {decisions_label}/README.md states"
        for number, names in sorted(files.items())
        if len(names) > 1
    ]
    merged = _target_branch_decisions(root, decisions_label, feature=feature)
    if merged is None:
        return problems
    ref, remote, at_base = merged
    taken: dict[int, str] = {}
    for name in remote:
        number = name.partition("-")[0]
        if number.isdecimal():
            taken.setdefault(int(number), name)
    free = max([*files, *taken], default=0) + 1
    for number, names in sorted(files.items()):
        other = taken.get(number)
        # Two local files are reported above; a file the merge base already
        # held is not new here, whatever the default branch did with it later.
        if len(names) != 1 or other is None or names[0] in remote | at_base:
            continue
        problems.append(
            f"{decisions_label}: number {number:03d} of {names[0]} is taken on {ref} "
            f"by {other}; rename {names[0]} to the next free number, {free:03d}, "
            "and correct the references to it"
        )
    return problems


def _target_branch_decisions(
    root: Path, decisions_dir: str, *, feature: dict[str, Any] | None = None
) -> tuple[str, set[str], set[str]] | None:
    """The default branch's remote-tracking ref, the decision file names it
    holds, and the names the merge base with it holds; None when the
    repository has no such ref to compare with."""
    def names(revision: str) -> set[str]:
        listed = subprocess.run(
            [
                "git",
                "ls-tree",
                "--name-only",
                "-z",
                revision,
                "--",
                f"{decisions_dir.rstrip('/')}/",
            ],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return {Path(entry).name for entry in listed.split("\0") if entry}

    try:
        ref = f"refs/remotes/origin/{workspace.selected_branch_name(root, feature)}"
        remote = names(ref)
        base = subprocess.run(
            ["git", "merge-base", "HEAD", ref],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        at_base = names(base) if base else set()
    except (ValueError, OSError, subprocess.CalledProcessError):
        return None
    return ref.removeprefix("refs/remotes/"), remote, at_base


# --- Claude Code hooks -----------------------------------------------------------


def hook_operator_question(payload: dict[str, Any], root: Path) -> tuple[int, str]:
    """Check question structure, then record the checked question
    (`operator_record.display`) without changing lifecycle records."""
    from adlc import operator_questions, operator_record

    problem = operator_questions.validate(payload)
    if not problem:
        from adlc import coordination, lead

        slug = operator_record._slug(root)
        if slug and workspace.state_path(root, slug).is_file():
            ws = state.load(root, slug)
            if lead.enabled(ws.state):
                try:
                    with coordination.coordination_lock(ws.directory / coordination.STATE_FILE):
                        lead.checkpoint(state.load(root, slug))
                except StateError as error:
                    return 2, state.refusal(error)
        problem = operator_record.display(payload, root)
    return (2, "adlc question: " + problem) if problem else (0, "")


def hook_stop(payload: dict[str, Any], root: Path) -> tuple[int, str]:
    """Check records last written by the ending session under their locks,
    then take the record's turn-end step with that decision.

    This hook writes the `Stop` event line itself, because the turn-end
    attention it sends must follow that line (`operator_record.turn_end`)."""
    from adlc import operator_record

    code, message = _stop_decision(payload, root)
    operator_record.turn_end(payload, "claude-code", root, stop_allowed=code == 0)
    return code, message


def _stop_decision(payload: dict[str, Any], root: Path) -> tuple[int, str]:
    marker = payload.get("stop_hook_active", False)
    if marker is True:
        return 0, ""
    if marker is not False:
        # Only the literal Boolean is the recursion marker. `"false"`, `1`, or
        # `null` is a payload this hook did not expect, and a marker read as
        # truthy would skip the validation the hook exists to run.
        return 2, "adlc hook: stop_hook_active is not a Boolean."
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
        return 2, "adlc hook: session_id is missing or invalid."
    messages: list[str] = []
    for path in workspace.state_paths(root):
        if not state.record_lock_path(path.parent).is_file():
            continue
        with state.record_lock(path.parent) as note:
            try:
                writer = json.load(note)
            except (ValueError, OSError):
                continue
            if not isinstance(writer, dict) or writer.get("session_id") != session_id:
                continue
            run = None
            try:
                parsed = timeline.load_state(path)
                if not execution.is_live(parsed):
                    continue
                run = lifecycle.open_run(parsed)
                ws = Workspace(
                    root=root, slug=path.parent.name, path=path, state=parsed
                )
                if parsed.get("status") == "closed":
                    found = state.problems(ws)
                else:
                    item = timeline.check_locked(root, path, parsed)
                    found = timeline.check_problems(item)
            except Exception as error:  # noqa: BLE001 - hook input boundary
                found = [state.unreadable_record(error)]
            if not found:
                continue
            owner = f"{run['stage']} / {run['tool']}" if run else "no run is open"
            action = (
                "change nothing in this workspace; the feature's coordinator "
                "repairs the record or resets the stage"
                if run and run.get("tool") != "claude-code"
                else "repair this session's invalid record with ./adlc; for a report edit, "
                "inspect and move aside or restore the file, then repeat the command"
            )
            messages.append(
                f"{path.parent.name}: owner: {owner}; {action}.\n  "
                + "\n  ".join(found[:20])
            )
    if messages:
        return (
            2,
            "adlc hook: this session's lifecycle records are invalid.\n"
            + "\n".join(messages),
        )
    return 0, ""


#: The caller's step after a hook payload that is not a readable JSON object.
HOOK_PAYLOAD_NEXT = "send the hook event's JSON object on stdin and run the hook again"
#: The hooks that record an answer or a turn end. They never block: a record
#: failure must not erase the operator's prompt or hold the agent's turn.
RECORD_HOOKS = frozenset({"operator-answer", "operator-turn-end"})


def _run_hook(
    name: str, root: Path, tool: str = "claude-code", hook_version: int = 0
) -> int:
    """Read the hook payload from stdin and apply the named hook.

    `hook_version` is the coordinator hook version that the configuration
    passed with `--hook-version`; a coordinator hook reads it from the
    payload's `hook_version`."""
    # Each refusal is content-free on purpose: the payload holds the agent's
    # own file contents and arguments, and a hook message is not a place for
    # them.
    problem = ""
    payload: Any = None
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except (OSError, UnicodeError):
        problem = "the hook payload is unreadable"
    except json.JSONDecodeError:
        problem = "the hook payload is not valid JSON"
    if not problem and not isinstance(payload, dict):
        problem = "the hook payload is not a JSON object"
    if problem:
        print(state.refusal(StateError(problem, HOOK_PAYLOAD_NEXT)), file=sys.stderr)
        # Exit 2 would erase the operator's prompt or keep the turn open.
        return 0 if name in RECORD_HOOKS else 2
    from adlc import operator_record

    if name == "operator-answer":
        operator_record.answer(payload, tool, root)
        return 0
    if name == "operator-turn-end":
        operator_record.turn_end(payload, tool, root, stop_allowed=True)
        return 0

    if name.startswith("coordinator-"):
        from adlc import coordination

        handler = {
            "coordinator-stop": coordination.coordinator_stop,
            "coordinator-tool-failure": coordination.coordinator_tool_failure,
            "coordinator-session-start": coordination.coordinator_session_start,
            "coordinator-pre-shell": coordination.coordinator_pre_shell,
        }[name]
        payload = coordination.native_coordinator_payload(payload, tool)
        payload["hook_version"] = hook_version
    else:
        handler = {
            "pre-tool-use": hook_pre_tool_use,
            "operator-question": hook_operator_question,
            "stop": hook_stop,
        }[name]
    code, message = handler(payload, root)
    if (
        tool == "codex"
        and name == "coordinator-stop"
        and code == 2
        and message.startswith("adlc coordinator: continue ")
    ):
        print(json.dumps({"decision": "block", "reason": message}))
        return 0
    if message:
        # Claude Code reads the JSON of a successful `PostToolUse` hook from
        # standard output; every other hook speaks to the agent on standard error.
        print(message, file=sys.stderr)
    return code


# --- the command line ----------------------------------------------------------


def _audit_arguments(parser: argparse.ArgumentParser) -> None:
    """The fallback identity for a harness the command cannot measure.

    `./adlc` resolves the model and effort from the session and from the
    driver's launch values first; these apply only when neither exists.
    `--provider` is accepted so an old invocation still parses, and ignored.
    """
    parser.add_argument("--model", default="", help="fallback model id")
    parser.add_argument("--provider", default="", help=argparse.SUPPRESS)
    parser.add_argument("--effort", default="", help="fallback effort")


class RefusingParser(argparse.ArgumentParser):
    """An argument parser whose wrong-argument error is an ordinary refusal,
    with its actor and next step: argparse's own error output names neither.
    `add_subparsers` gives every subcommand parser this class."""

    def error(self, message: str) -> NoReturn:
        # `refusal` prints the `adlc:` prefix; a subcommand adds its own name.
        command = self.prog.removeprefix("adlc").strip()
        raise StateError(
            f"{command}: {message}" if command else message,
            f"correct the arguments (`./{self.prog} --help` lists them) and run "
            "the command again (CLI syntax error — fix the flags and retry; "
            "do not report worker_done failed)",
        )


class _EquivalentAlias(argparse.Action):
    """Refuse conflicting aliases before any command effect."""

    def __call__(self, parser, namespace, values, option_string=None):
        previous = getattr(namespace, "_alias_" + self.dest, None)
        if previous is not None:
            equivalent = (
                stops.normalize_route(previous) == stops.normalize_route(values)
                if self.dest == "route"
                else _identifiers(previous) == _identifiers(values)
            )
            if not equivalent:
                parser.error(f"conflicting values for {' / '.join(self.option_strings)}")
            if self.dest == "route" and stops.SECURED in (previous, values):
                values = stops.SECURED
        setattr(namespace, "_alias_" + self.dest, values)
        setattr(namespace, self.dest, values)


def build_parser() -> argparse.ArgumentParser:
    parser = RefusingParser(prog="adlc", description="The ADLC lifecycle command.")
    commands = parser.add_subparsers(dest="command", required=True)

    begin = commands.add_parser("begin", help="open a stage run (p1-start)")
    begin.add_argument("stage", choices=STAGE_ARGUMENTS)
    begin.add_argument("slug")
    begin.add_argument("--tool", required=True, choices=execution.TOOLS)
    _audit_arguments(begin)
    begin.add_argument("--target", default="")
    begin.add_argument(
        "--repair",
        action="store_true",
        help="implement only: open a post-acceptance build-cell repair run without a phase target",
    )
    begin.add_argument("--title", default="")
    begin.add_argument(
        "--base-branch",
        default="",
        help="first specification: remote base and delivery branch; saved choices take precedence",
    )
    begin.add_argument(
        "--unlinked",
        action="store_true",
        help="first stage only: record the operator's explicit choice to omit a "
        "Linear issue",
    )
    begin.add_argument(
        "--description",
        default="",
        help="first stage: the description of the Linear issue it creates",
    )
    begin.add_argument(
        "--team",
        default="",
        help="first stage: the Linear team key; default the configured or only connected team",
    )
    begin.add_argument(
        "--area",
        default="",
        help="first stage: the Linear Area label and project routing for the created issue",
    )

    finish_command = commands.add_parser(
        "finish", help="write the stage entry (p3-finish)"
    )
    finish_command.add_argument("slug")
    finish_command.add_argument("--verdict", required=True)
    finish_command.add_argument("--notes", required=True)
    finish_command.add_argument("--tool", required=True, choices=execution.TOOLS)
    _audit_arguments(finish_command)
    finish_command.add_argument("--risk", default="", choices=("", *lifecycle.RISKS))
    finish_command.add_argument("--phases", default="")
    finish_command.add_argument("--review", default="")
    finish_command.add_argument(
        "--boundary",
        default="",
        help="scope only: one sentence, the Boundary line of the scope comment",
    )
    finish_command.add_argument(
        "--operator-words",
        default="",
        help="accept only: explicit operator end and stated overall result",
    )
    finish_command.add_argument("--end-trial", action="store_true")
    finish_command.add_argument("--acknowledge-untried", action="store_true")
    finish_command.add_argument("--acknowledge-defects", action="store_true")
    finish_command.add_argument(
        "--document",
        action="append",
        default=[],
        metavar="KEY=PATH",
        help="record a document path, e.g. --document feature_spec=docs/...",
    )

    wait = commands.add_parser("wait", help="record a wait (p4-explicit-waits)")
    wait_actions = wait.add_subparsers(dest="action", required=True)
    wait_open = wait_actions.add_parser("open")
    wait_open.add_argument("slug")
    wait_open.add_argument("--kind", required=True, choices=execution.WAIT_KINDS)
    wait_open.add_argument("--reason", required=True)
    wait_open.add_argument("--part", default="")
    wait_open.add_argument("--trial-report", default="")
    wait_open.add_argument("--retain-part", action="append", default=[])
    wait_close = wait_actions.add_parser("close")
    wait_close.add_argument("slug")
    wait_close.add_argument("--kind", required=True, choices=execution.WAIT_KINDS)
    wait_close.add_argument(
        "--disposition", default="", choices=("", *acceptance.DISPOSITIONS)
    )
    wait_close.add_argument("--operator-words", default="")
    wait_close.add_argument("--reason", default="")

    workflow_command = commands.add_parser(
        "workflow",
        help="change this feature's route, stops, or critic harnesses",
    )
    workflow_command.add_argument("slug")
    workflow_command.add_argument("--route", "--reviews", dest="route", default="", action=_EquivalentAlias)
    workflow_command.add_argument("--stops", default="")
    workflow_command.add_argument("--critic", "--review", dest="review", default=None, action=_EquivalentAlias)

    design_decision_command = commands.add_parser(
        "design-decision",
        help="record a design decision that the specification answered no",
    )
    design_decision_command.add_argument("slug")
    design_decision_command.add_argument(
        "named", help="the design decision that the work shows"
    )

    hold_command = commands.add_parser(
        "hold", help="add a read point before the derived next stage"
    )
    hold_command.add_argument("slug")

    operator_hold_command = commands.add_parser(
        "operator-hold",
        help="hold the feature on the operator's words, or release it",
    )
    operator_hold_command.add_argument("slug")
    operator_hold_command.add_argument("--release", action="store_true")
    operator_hold_command.add_argument(
        "--by", required=True, choices=OPERATOR_HOLD_PARTIES
    )

    delivery_hold_command = commands.add_parser(
        "delivery-hold",
        help="attach, inspect, or release a persistent non-operator delivery hold",
    )
    delivery_hold_command.add_argument("slug")
    delivery_hold_command.add_argument(
        "--reason",
        default="",
        help="one-line reason for holding delivery",
    )
    delivery_hold_command.add_argument(
        "--release",
        action="store_true",
        help="release an active delivery hold",
    )
    delivery_hold_command.add_argument(
        "--status",
        action="store_true",
        help="inspect the delivery hold without modifying it",
    )
    delivery_hold_command.add_argument("--json", action="store_true")

    confirm_command = commands.add_parser(
        "confirm",
        help="record the operator's confirmation of the complexity and the workflow",
    )
    confirm_command.add_argument("slug")

    risk_command = commands.add_parser(
        "risk", help="correct this feature's security risk class"
    )
    risk_command.add_argument("slug")
    risk_command.add_argument("risk", choices=lifecycle.RISKS)

    present_command = commands.add_parser(
        "present", help="measure a presentation-only launch before its question"
    )
    present_command.add_argument("slug")
    present_command.add_argument("--dispatched", required=True)
    present_command.add_argument("--tool", required=True, choices=execution.TOOLS)

    approve_command = commands.add_parser(
        "approve", help="record the operator's answer to the open approval"
    )
    approve_command.add_argument("slug")
    approve_command.add_argument(
        "--answer", required=True, choices=("go", "stop", "explain")
    )
    approve_command.add_argument("--object", choices=("merge",), default="")
    approve_command.add_argument("--prepared", default="")
    approve_command.add_argument("--summary", default="")
    approve_command.add_argument("--reason", default="")
    approve_command.add_argument(
        "--full-run",
        action="store_true",
        help="with --object merge --answer go: start the full test run of the "
        "default branch after the push",
    )

    pause_command = commands.add_parser("pause", help="pause the open run")
    pause_command.add_argument("slug")

    phase = commands.add_parser(
        "phase", help="open, close, cancel, or transfer a phase (p2-phases)"
    )
    phase_actions = phase.add_subparsers(dest="action", required=True)
    for action in ("start", "end", "cancel", "transfer"):
        sub = phase_actions.add_parser(action)
        sub.add_argument("slug")
        sub.add_argument("phase")
        if action == "end":
            sub.add_argument(
                "--notes",
                default="",
                help="one sentence on what the phase delivered (required when linked)",
            )
        if action in ("cancel", "transfer"):
            sub.add_argument("--decision", required=True)
            sub.add_argument("--by", required=True, choices=("user", "default"))
        if action == "transfer":
            sub.add_argument("--destination", required=True)

    brief_command = commands.add_parser(
        "brief", help="reprint the stage brief without a transition"
    )
    brief_command.add_argument("slug")
    brief_command.add_argument(
        "--stage", default="", choices=("", *workflow_rules.STAGE_IDS)
    )
    brief_command.add_argument("--tool", required=True, choices=execution.TOOLS)
    _audit_arguments(brief_command)
    brief_command.add_argument("--target", default="")

    next_command = commands.add_parser("next", help="the derived next stage")
    next_command.add_argument("slug")

    decide_command = commands.add_parser(
        "decide", help="record a decision or a risk acceptance"
    )
    decide_command.add_argument("slug")
    decide_command.add_argument("--question", default="")
    decide_command.add_argument(
        "--risk-acceptance",
        default="",
        choices=(
            "",
            *sorted(
                workflow_rules.SKIPPABLE_REVIEWS
                - {workflow_rules.FULL_VERIFICATION_SKIP}
            ),
        ),
        help="accept skipping a security review or a low-risk plan review",
    )
    decide_command.add_argument("--decision", default="")
    decide_command.add_argument("--by", default="", choices=("user", "default"))
    decide_command.add_argument("--phase-answer", default="", metavar="D<n>")
    decide_command.add_argument(
        "--phase-action", default="", choices=documents.PHASE_ACTIONS
    )
    decide_command.add_argument("--default", default="")
    decide_command.add_argument(
        "--default-accepted", default="", choices=("true", "false")
    )
    decide_command.add_argument(
        "--class",
        dest="klass",
        default="",
        choices=("", *lifecycle.DECISION_CLASSES),
        help="what the decision is about; required with --by user",
    )
    decide_command.add_argument("--review", default="")
    decide_command.add_argument("--promoted", default="")

    spend = commands.add_parser(
        "spend",
        help="admit or launch a paid command, record its cost, or record a budget increase",
        epilog="Use spend run <slug> <start options> -- <command> [args...] to launch after admission.",
    )
    spend_actions = spend.add_subparsers(dest="action", required=True)
    authorize = spend_actions.add_parser("authorize")
    authorize.add_argument("slug")
    authorize.add_argument("--question", required=True, metavar="Q<n>")
    authorize.add_argument(
        "--decision", required=True, help="the operator's affirmative words"
    )
    authorize.add_argument("--additional-usd", required=True)
    authorize.add_argument(
        "--default-accepted", required=True, choices=("true", "false")
    )
    start = spend_actions.add_parser(
        "start",
        description="Use start for admission alone or run with -- <command> [args...] to launch it.",
    )
    start.add_argument("slug")
    start.add_argument("--item", required=True)
    start.add_argument("--kind", required=True, choices=spending.KINDS)
    for name in ("basis", "units", "calls"):
        start.add_argument(f"--{name}", required=True)
    start.add_argument(
        "--outside-usd",
        default="0",
        help="dollar ceilings of the models that the stack does not record",
    )
    for name in ("account", "target"):
        start.add_argument(f"--{name}", default="")
    start.add_argument("--harness")
    start.add_argument("--model")
    end = spend_actions.add_parser("end")
    end.add_argument("slug")
    end.add_argument("paid_run", metavar="P<n>")
    for meter in spending.METERS:
        end.add_argument(
            f"--{meter}", default=None, help="reported spend; omit when unknown"
        )
    end.add_argument("--unknown", action="append", default=[], choices=spending.METERS)
    end.add_argument("--evidence", default="")

    observe_command = commands.add_parser(
        "observe", help="record one process note when its event occurs"
    )
    observe_command.add_argument("slug")
    observe_command.add_argument(
        "--kind", required=True, choices=observations.NOTE_KINDS
    )
    observe_command.add_argument("--note", required=True, help="one line, your words")
    observe_command.add_argument("--subject", help=observations.SUBJECT_HELP)
    observe_command.add_argument(
        "--from",
        dest="from_party",
        default="",
        choices=("", "operator"),
        help="the operator's complaint, correction, or comment, in your words",
    )
    # Not `tool`: every command with that attribute resolves a model identity,
    # and a note needs none.
    observe_command.add_argument(
        "--tool",
        dest="note_tool",
        default="",
        choices=("", *execution.TOOLS),
        help="the harness that records the note; default: the open run's",
    )

    question = commands.add_parser("question", help="open or answer a question")
    question_actions = question.add_subparsers(dest="action", required=True)
    question_add = question_actions.add_parser("add")
    question_add.add_argument("slug")
    question_add.add_argument("question")
    question_add.add_argument(
        "--class",
        dest="klass",
        required=True,
        choices=lifecycle.DECISION_CLASSES,
    )
    question_add.add_argument(
        "--default",
        default="",
        help="what the agent would do unasked; required except on security",
    )
    question_answer = question_actions.add_parser("answer")
    question_answer.add_argument("slug")
    question_answer.add_argument("id")
    question_answer.add_argument("--decision", required=True)
    question_answer.add_argument("--by", required=True, choices=("user", "default"))
    question_answer.add_argument(
        "--default-accepted",
        dest="default_accepted",
        default="",
        choices=("", "true", "false"),
        help="whether the proposed default stood; required when one was stated",
    )
    question_answer.add_argument("--review", default="")
    question_answer.add_argument(
        "--phase-action", default="", choices=documents.PHASE_ACTIONS
    )

    retrospective_command = commands.add_parser(
        "retrospective",
        help="print the measured sections of a feature's retrospective",
    )
    retrospective_command.add_argument("slug")

    findings_command = commands.add_parser(
        "findings",
        help="one row per decided review finding, across active and archived features",
    )
    findings_command.add_argument(
        "--since",
        default="",
        metavar="YYYY-MM-DD",
        help="only findings decided on or after this day",
    )
    findings_command.add_argument(
        "--after-commit",
        default="",
        metavar="COMMIT",
        help="only findings that the records of this commit do not hold",
    )
    findings_command.add_argument(
        "--at-commit",
        default="",
        metavar="COMMIT",
        help="read the records of this commit, not the files of the checkout",
    )

    kpi_command = commands.add_parser(
        "kpi", help="what a feature cost, or one row per feature"
    )
    kpi_command.add_argument("slug", nargs="?", default="")
    kpi_modes = kpi_command.add_mutually_exclusive_group()
    kpi_modes.add_argument(
        "--all", dest="all_features", action="store_true", help="one row per feature"
    )
    kpi_modes.add_argument(
        "--review-convergence",
        action="store_true",
        help="compare review rounds across ten features",
    )

    stops_command = commands.add_parser(
        "stops", help="override this feature's stops entry"
    )
    stops_command.add_argument("slug")
    stops_command.add_argument(
        "--hold-after",
        dest="hold_after",
        default=None,
        help="comma-separated completed stages whose finish waits for approval",
    )
    stops_command.add_argument(
        "--hold-before",
        dest="hold_before",
        default=None,
        help="comma-separated successor stages whose predecessor waits",
    )
    stops_command.add_argument(
        "--ask-severity",
        dest="ask_severity",
        default=None,
        help="comma-separated severities whose findings the operator confirms",
    )
    stops_command.add_argument(
        "--ask-classes",
        dest="ask_classes",
        default=None,
        help="comma-separated decision classes whose findings the operator confirms",
    )
    stops_command.add_argument(
        "--ask-on-defer-or-reject-from",
        dest="ask_on_defer_or_reject_from",
        default=None,
        help="the severity from which a defer or reject is the operator's call",
    )
    stops_command.add_argument(
        "--ask-question-classes",
        dest="ask_question_classes",
        default=None,
        help="comma-separated decision classes whose questions reach the operator",
    )

    runners_command = commands.add_parser(
        "runners", help="override this feature's build harness and reviewer list"
    )
    runners_command.add_argument("slug")
    runners_command.add_argument(
        "--build",
        default=None,
        help="the default author harness, including implementation",
    )
    runners_command.add_argument(
        "--critic",
        "--review",
        dest="review",
        default=None,
        action=_EquivalentAlias,
        help="comma-separated ordered harnesses that review this feature",
    )
    for option in (
        "spec-model",
        "spec-effort",
        "plan-model",
        "plan-effort",
        "review-model",
        "review-effort",
        "review-reason",
        "light-model",
        "light-effort",
    ):
        runners_command.add_argument(f"--{option}", default=None)

    runners_command.add_argument("--clear-review-model", action="store_true")
    runners_command.add_argument("--stage", choices=workflow_rules.STAGE_IDS)
    runners_command.add_argument("--harness")
    runners_command.add_argument("--model")
    runners_command.add_argument("--effort")
    runners_command.add_argument("--clear-stage", action="store_true")
    for option in ("coordinator", "coordinator-model", "coordinator-effort"):
        runners_command.add_argument(f"--{option}", default=None)

    complexity_command = commands.add_parser(
        "complexity", help="set or confirm this feature's complexity"
    )
    complexity_command.add_argument("slug")
    complexity_command.add_argument("value")

    amend = commands.add_parser("amend", help="declare, edit, or ship a supersession")
    amend_actions = amend.add_subparsers(dest="action", required=True)
    amend_add = amend_actions.add_parser("add")
    amend_add.add_argument("slug")
    amend_add.add_argument("--document", required=True)
    amend_add.add_argument("--section", required=True)
    amend_add.add_argument("--current", required=True)
    amend_add.add_argument("--intended", required=True)
    amend_add.add_argument(
        "--effect",
        choices=(stops.WORDING, stops.BEHAVIOUR),
        default=stops.BEHAVIOUR,
    )
    amend_edit = amend_actions.add_parser("edit")
    amend_edit.add_argument("slug")
    amend_edit.add_argument("id")
    amend_edit.add_argument("--section")
    amend_edit.add_argument("--current")
    amend_edit.add_argument("--intended")
    amend_edit.add_argument("--effect", choices=(stops.WORDING, stops.BEHAVIOUR))
    amend_ship = amend_actions.add_parser("ship")
    amend_ship.add_argument("slug")
    amend_ship.add_argument("id")
    amend_ship.add_argument("--shipped-in", required=True)

    resolve_command = commands.add_parser(
        "resolve-pass", help="write one resolve pass under the reviews it covered"
    )
    resolve_command.add_argument("slug")
    resolve_command.add_argument("--reviews", required=True)
    resolve_command.add_argument(
        "--outcome", required=True, choices=workflow_rules.OUTCOMES
    )
    resolve_command.add_argument("--summary", required=True)
    resolve_command.add_argument("--tool", required=True, choices=execution.TOOLS)
    _audit_arguments(resolve_command)
    resolve_command.add_argument("--phases-added", default="")
    resolve_command.add_argument("--remaining", action="append", default=[])
    resolve_command.add_argument("--blocked", action="append", default=[])
    resolve_command.add_argument("--operator-question", action="append", default=[])

    link_command = commands.add_parser(
        "link",
        help="point an active feature at its Linear issue, and name the feature on it",
    )
    link_command.add_argument("slug")
    link_command.add_argument("url")

    task_command = commands.add_parser(
        "task",
        help="read or classify the feature's Linear issue, find a follow-up's open "
        "owner, file a follow-up or add its evidence, or post the completion",
    )
    task_actions = task_command.add_subparsers(dest="action", required=True)
    task_read = task_actions.add_parser(
        "read", help="print the issue's request, fenced as untrusted"
    )
    task_read.add_argument("slug")
    task_read.add_argument(
        "--save",
        action="store_true",
        help="write or refresh docs/features/<slug>/request.md from Linear",
    )
    task_feedback = task_actions.add_parser(
        "feedback", help="print the comments ADLC did not post, fenced as untrusted"
    )
    task_feedback.add_argument("slug")
    task_merged = task_actions.add_parser(
        "merged",
        help="verify the merge, then post the completion and complete the issue",
    )
    task_merged.add_argument("slug")
    task_merged.add_argument("--summary", required=True)
    task_follow_up = task_actions.add_parser(
        "follow-up",
        help="file work deferred beyond the feature as a child of its issue",
    )
    task_follow_up.add_argument("slug")
    task_follow_up.add_argument("--title", required=True)
    task_follow_up.add_argument(
        "--body-file", required=True, help="the body's file, or - for stdin"
    )
    task_follow_up.add_argument(
        "--priority",
        required=True,
        choices=linear.PRIORITIES,
        help="the proposed priority, which the operator can change in the delivery answer",
    )
    _classification_options(task_follow_up)
    task_classify = task_actions.add_parser(
        "classify",
        help="add the Area and Kind labels the feature's issue lacks; an existing "
        "label of either group stays",
    )
    task_classify.add_argument("slug")
    _classification_options(task_classify)
    task_owners = task_actions.add_parser(
        "owners",
        help="print the open Linear issues that may already own a follow-up's "
        "request, each marked eligible or not, fenced as untrusted",
    )
    task_owners.add_argument("slug")
    task_owners.add_argument(
        "--query",
        action="append",
        required=True,
        help="the request's main words; one to three, 3 to 120 characters each",
    )
    task_evidence = task_actions.add_parser(
        "evidence",
        help="add a follow-up as one evidence comment on its eligible open owner",
    )
    task_evidence.add_argument("slug")
    task_evidence.add_argument("--issue", required=True, help="the owner's key")
    task_evidence.add_argument(
        "--body-file", required=True, help="the body's file, or - for stdin"
    )

    timeline_command = commands.add_parser(
        "timeline",
        help="refresh and validate active schema-4 ADLC timelines",
    )
    timeline_command.add_argument(
        "--check",
        action="store_true",
        help="refresh safe stale active timelines and exit non-zero on invalid or edited output",
    )

    orca_command = commands.add_parser(
        "orca", help="start a feature in a new worktree, or drive its stages"
    )
    orca_actions = orca_command.add_subparsers(dest="action", required=True)
    browser = orca_actions.add_parser(
        "browser", help="retain one exact feature browser page"
    )
    browser_actions = browser.add_subparsers(dest="browser_operation", required=True)
    for operation in ("bind", "check", "release"):
        command = browser_actions.add_parser(operation)
        command.add_argument("slug")
        command.add_argument("--json", action="store_true")
        if operation == "bind":
            command.add_argument("--origin", default="")
            command.add_argument("--page", default="")
            command.add_argument(
                "--google-authorization", choices=("start", "clear"), default=""
            )
    for name in (
        "plan",
        "assignment",
        "verify-completion",
        "after-wake",
        "intake",
        "launch",
        "switch-after-usage-limit",
    ):
        command = orca_actions.add_parser(name)
        if name == "assignment":
            command.add_argument("operation", choices=("show", "drop"))
        command.add_argument("slug")
        command.add_argument("--json", action="store_true")
        if name == "intake":
            command.add_argument("--message", default="")
            command.add_argument("--inspected", action="store_true")
        if name == "launch":
            command.add_argument(
                "--deliver",
                action="store_true",
                help="start a delivery worker for a closed feature whose delivery "
                "is unfinished",
            )
            command.add_argument(
                "--repair",
                action="store_true",
                help="start a build-cell repair worker after an accepted non-close stage",
            )
            command.add_argument(
                "--reason",
                default="",
                help="why the post-acceptance repair is needed: one line, your words",
            )
    for name in ("coordinator", "record"):
        command = orca_actions.add_parser(name)
        command.add_argument("slug")
        command.add_argument("--json", action="store_true")
    orca_reset = orca_actions.add_parser(
        "reset",
        help="stop a stuck stage attempt, save its changes under a private ref, "
        "and start the stage again in a new terminal",
    )
    orca_reset.add_argument("slug")
    orca_reset.add_argument(
        "--reason", default="", help="why the stage is reset: one line, your words"
    )
    orca_reset.add_argument(
        "--resume",
        action="store_true",
        help="record the operator's resume answer to an exhausted attempt chain",
    )
    orca_reset.add_argument("--json", action="store_true")
    orca_observe = orca_actions.add_parser(
        "observe",
        help="save one coordinator note for a commit or publication after close",
    )
    orca_observe.add_argument("slug")
    orca_observe.add_argument("--kind", choices=observations.NOTE_KINDS)
    orca_observe.add_argument("--note", default="", help="one line, your words")
    orca_observe.add_argument("--subject", help=observations.SUBJECT_HELP)
    orca_observe.add_argument(
        "--from",
        dest="from_party",
        default="",
        choices=("", "operator"),
        help="the operator's complaint, correction, or comment, in your words",
    )
    orca_need = orca_actions.add_parser(
        "specification-model",
        help="save the specification selection of the need the coordinator judged",
    )
    orca_need.add_argument("slug")
    orca_need.add_argument(
        "--need",
        required=True,
        help="bounded, ordinary, substantial, exceptional, or insufficient-evidence",
    )
    orca_need.add_argument("--reason", required=True, help="one line, your words")
    orca_need.add_argument("--json", action="store_true")
    question = orca_actions.add_parser(
        "question",
        help="record the coordinator's shown question and the operator's answer",
    )
    question.add_argument("operation", choices=("answer",))
    question.add_argument("slug")
    question.add_argument("--text", required=True, help="one line: the question")
    question.add_argument("--default", default="")
    question.add_argument(
        "--class", dest="klass", default="", choices=("", *lifecycle.DECISION_CLASSES)
    )
    question.add_argument("--decision", default="")
    question.add_argument(
        "--default-accepted", choices=("true", "false"), default="false"
    )
    question.add_argument("--phase-action", default="", choices=documents.PHASE_ACTIONS)
    orca_start = orca_actions.add_parser(
        "start", help="a new worktree whose specification runs at the policy's model"
    )
    orca_start.add_argument("slug")
    orca_start.add_argument(
        "--base-branch",
        default="",
        help="remote base and delivery branch; default: repository base_branch, then origin/HEAD",
    )
    orca_start.add_argument("--title", default="")
    orca_start.add_argument("--description", default="")
    orca_start.add_argument("--linear-issue", default="")
    orca_start.add_argument("--build", default=None)
    orca_start.add_argument("--lead", default=None, metavar="[HARNESS:]MODEL")
    orca_start.add_argument("--execution-mode", choices=("lead", "coordinator"), default=None)
    orca_start.add_argument("--critic", "--review", dest="review", default=None, action=_EquivalentAlias)
    orca_start.add_argument(
        "--route",
        "--reviews",
        dest="route",
        default="",
        action=_EquivalentAlias,
        help="the operator's route entry of references/stops.yml; selects stages, "
        "while --critic selects reviewer harnesses",
    )
    orca_start.add_argument("--spec-model", default=None)
    orca_start.add_argument("--spec-harness", default=None)
    orca_start.add_argument("--spec-effort", default=None)
    for option in ("coordinator", "coordinator-model", "coordinator-effort"):
        orca_start.add_argument(f"--{option}", default=None)
    orca_start.add_argument(
        "--despite-blockers",
        default="",
        help="the operator's reason to start although an issue that blocks "
        "--linear-issue is not done",
    )
    orca_start.add_argument(
        "--stops",
        default="",
        help="the operator's stops entry of references/stops.yml; the first "
        "begin records it as the operator's decision instead of calculating one",
    )
    orca_start.add_argument(
        "--hold-delivery",
        action="store_true",
        help="attach a persistent non-operator delivery hold so closed delivery "
        "waits for explicit release",
    )
    orca_start.add_argument(
        "--hold-delivery-reason",
        default="",
        help="one-line reason for the delivery hold attached with --hold-delivery",
    )

    lead_command = commands.add_parser("lead", help="inspect or resume the feature's Lead Author")
    lead_actions = lead_command.add_subparsers(dest="action", required=True)
    for action in ("status", "checkpoint", "resume", "publish-notes"):
        lead_actions.add_parser(action).add_argument("slug")
    replace_lead = lead_actions.add_parser(
        "replace",
        help="launch an eligible replacement Lead after the previous Lead exits",
    )
    replace_lead.add_argument("slug")
    replace_lead.add_argument(
        "--lead",
        dest="lead_model",
        default=None,
        help="replacement Lead harness or harness:model (default: best eligible replacement)",
    )

    delegate = commands.add_parser("delegate", help="launch one bounded sequential coding task")
    delegate.add_argument("slug")
    delegate.add_argument("--prompt", required=True)
    delegate.add_argument("--files", nargs="*", default=[])
    critic = commands.add_parser("critic", help="launch the currently owed independent critic")
    critic_actions = critic.add_subparsers(dest="action", required=True)
    critic_actions.add_parser("launch").add_argument("slug")
    child = commands.add_parser("child", help="observe and accept a saved child result")
    child_actions = child.add_subparsers(dest="action", required=True)
    for action in ("wait", "collect", "accept"):
        operation = child_actions.add_parser(action)
        operation.add_argument("slug")
        operation.add_argument("request")
        if action == "accept":
            operation.add_argument("--supplement", type=json.loads, help="Missing review facts as JSON, keyed by verdict or canonical finding ID")

    regression_command = commands.add_parser(
        "regression",
        help="the batch run of the default branch: run it at the checked-out "
        "commit, or report its results and the reminder of a due run",
    )
    regression_actions = regression_command.add_subparsers(dest="action", required=True)
    regression_actions.add_parser(
        "run",
        help="run the full regression, the slow tier included, at the "
        "checked-out commit, record the attempt, and publish it to origin",
    )
    regression_actions.add_parser(
        "status",
        help="print the batch results of origin's default branch, and the "
        "reminder of a due batch run",
    )

    reach_command = commands.add_parser(
        "reach",
        help="sync or publish the test reachability map (.adlc-cache/reach.json) via origin",
    )
    reach_actions = reach_command.add_subparsers(dest="action", required=True)
    reach_actions.add_parser(
        "sync",
        help="fetch origin's shared reachability map into .adlc-cache/reach.json when newer or missing",
    )
    reach_actions.add_parser(
        "publish",
        help="publish .adlc-cache/reach.json to origin's refs/adlc/reach",
    )

    quota_command = commands.add_parser(
        "quota",
        help="print each quota pool and its cutoff, or set the operator's cutoff of a pool",
    )
    quota_actions = quota_command.add_subparsers(dest="action")
    quota_cutoff = quota_actions.add_parser(
        "cutoff",
        help="set or clear the used percentage at which automatic selection skips a pool "
        "(0 blocks it)",
    )
    quota_cutoff.add_argument("pool", choices=quota.POOLS)
    quota_value = quota_cutoff.add_mutually_exclusive_group(required=True)
    quota_value.add_argument("percent", nargs="?", type=int)
    quota_value.add_argument("--clear", action="store_true")

    merge_command = commands.add_parser(
        "merge",
        help="propose a closed feature's delivery before any check; after the "
        "answer go, check it and deliver a passed candidate",
    )
    merge_command.add_argument("slug")
    merge_command.add_argument("--continuation", default="", help=argparse.SUPPRESS)
    merge_command.add_argument(
        "--delivery-operation",
        choices=("prepare", "execute"),
        default="prepare",
        help=argparse.SUPPRESS,
    )
    merge_command.add_argument(
        "--execute",
        action="store_true",
        help="perform the approved prepare result's remaining delivery writes",
    )
    merge_command.add_argument("--source", default="", help="the approved source sha")
    merge_command.add_argument("--target", default="", help="the approved target sha")
    merge_command.add_argument(
        "--open-failure",
        default="",
        help="the regression failure the approval acknowledged: the commit the "
        "prepare printed, or none; required with --execute",
    )
    merge_command.add_argument(
        "--summary",
        default="",
        help="the completion comment's two to four sentences; required with --execute",
    )
    merge_command.add_argument(
        "--json", action="store_true", help="print the prepare result as JSON"
    )
    # Set only by the prepare that built the merge candidate and hands the
    # rest to the candidate's own `./adlc`: that command counted the attempt.
    merge_command.add_argument(
        "--attempt-counted", action="store_true", help=argparse.SUPPRESS
    )
    # Set only by outer delivery holding `heavy_run` across Git writes so it
    # releases the lock before `post-completion` and `regression.start_full_run`.
    merge_command.add_argument(
        "--stop-after-push", action="store_true", help=argparse.SUPPRESS
    )

    commit_command = commands.add_parser(
        "commit", help="commit the completed stage's feature work, and nothing else"
    )
    commit_command.add_argument("slug")
    commit_command.add_argument("--message", required=True)
    commit_command.add_argument(
        "--paths",
        nargs="*",
        default=[],
        help="repository paths this stage changed, besides its workspace",
    )
    commit_command.add_argument(
        "--json", action="store_true", help="print the result as one JSON object"
    )

    verify_command = commands.add_parser(
        "verify",
        help="run static checks; --debug runs a stage worker's named or "
        "change-derived cases; --full explicitly requests final whole-suite evidence",
    )
    verify_command.add_argument("slug")
    verify_command.add_argument(
        "selections",
        nargs="*",
        metavar="SELECTION",
        help="with --debug: the named selections, written after all options",
    )
    verify_command.add_argument(
        "--full", action="store_true", help="explicitly run final whole-suite checks"
    )
    verify_command.add_argument(
        "--rerun",
        action="store_true",
        help="run again even when a recorded run of the same tree could be reused "
        "(a final run, or with --debug --feature a passed feature run); with "
        "--debug and named selections, execute every selected case and copy no "
        "earlier outcome",
    )
    verify_command.add_argument(
        "--env",
        action="append",
        metavar="NAME=VALUE",
        help="with --debug --rerun and named selections: set the variable for "
        "the test processes; the local verification record stores the name and "
        "the value, so a credential never goes here",
    )
    verify_command.add_argument(
        "--debug",
        nargs="*",
        metavar="SELECTION",
        help="run the named selections (node IDs, test module paths, dotted "
        "module names, or directories below a tier root), written directly "
        "after --debug or after all options, or with no selection the cases the "
        "open run's uncommitted change selects, and record them as debug "
        "evidence",
    )
    verify_command.add_argument(
        "--feature",
        nargs="*",
        metavar="TEST_MODULE",
        help="with --debug, for a code critic: run the delivery check's selection "
        "for the feature's own change, plus the named whole test modules",
    )
    verify_command.add_argument(
        "--base",
        nargs="*",
        metavar="NODE_ID",
        help="with --debug: run the named cases at the merge base "
        "with the default branch in a temporary copy and record them as the base "
        "proof of a pre-existing failure; exit 0 when every case completed, also "
        "a failed one. Name the failing node IDs in one invocation, including "
        "every case of one or more modules; module paths are refused",
    )
    verify_command.add_argument(
        "-k",
        "--keyword",
        metavar="EXPR",
        help="with --debug: narrow the selection with a pytest keyword expression",
    )
    verify_command.add_argument(
        "-m",
        "--marker",
        metavar="EXPR",
        help="with --debug: narrow the selection with a pytest marker expression",
    )

    archive_command = commands.add_parser(
        "archive", help="move terminal feature workspaces into the archive"
    )
    archive_command.add_argument("slugs", nargs="+")

    commands.add_parser(
        "cleanup", help="remove local metadata left by archived features"
    )

    status_command = commands.add_parser("status", help="the local report")
    status_command.add_argument("slug")

    validate = commands.add_parser("validate", help="check the records on disk")
    validate.add_argument("slug", nargs="?", default="")
    validate.add_argument(
        "--all",
        dest="all_features",
        action="store_true",
        help="check every feature record; an optional slug supplies selected-branch context",
    )

    hook = commands.add_parser("hook", help="a native hook entry point")
    hook.add_argument(
        "--tool", choices=("claude-code", "codex", "grok"), default="claude-code"
    )
    hook.add_argument(
        "--hook-version",
        type=int,
        default=0,
        help="the coordinator hook version that the configuration passes",
    )
    hook.add_argument(
        "event",
        choices=(
            "pre-tool-use",
            "operator-question",
            "operator-answer",
            "operator-turn-end",
            "stop",
            "coordinator-stop",
            "coordinator-tool-failure",
            "coordinator-session-start",
            "coordinator-pre-shell",
        ),
    )

    init_parser = commands.add_parser("init", help="Initialize ADLC in a Git checkout.")
    init_parser.add_argument("--self", dest="self_mode", action="store_true")
    init_parser.add_argument("--subpath", default="")
    init_parser.add_argument(
        "--version", default="", help="the release to pin; default: this package's"
    )
    init_parser.add_argument("--requirements-url", default="")
    init_parser.add_argument("--requirements-sha256", default="")

    commands.add_parser("install", help="Build and verify the pinned ADLC environment.")
    commands.add_parser(
        "doctor", help="Read setup checks and remaining person actions."
    )
    commands.add_parser(
        "sync", help="Materialize local ADLC binaries, guides, and coordinator files."
    )

    upgrade_parser = commands.add_parser(
        "upgrade", help="Upgrade `.adlc/lock` and wrappers safely."
    )
    upgrade_parser.add_argument("--self", dest="self_mode", action="store_true")
    upgrade_parser.add_argument("--subpath", default="")
    upgrade_parser.add_argument(
        "--version", default="", help="the release to pin; default: the latest"
    )
    upgrade_parser.add_argument("--requirements-url", default="")
    upgrade_parser.add_argument("--requirements-sha256", default="")

    worktree_parser = commands.add_parser(
        "worktree", help="Orca worktree lifecycle helpers."
    )
    worktree_sub = worktree_parser.add_subparsers(dest="worktree_action", required=True)
    worktree_sub.add_parser("setup", help="Initialize ADLC inside a new Orca worktree.")
    worktree_sub.add_parser(
        "archive", help="Release ADLC resources before archiving a worktree."
    )

    heavy_parser = commands.add_parser(
        "heavy-run",
        help="Run a heavy command under the machine-wide ADLC lock.",
    )
    heavy_parser.add_argument("heavy_args", nargs=argparse.REMAINDER)

    return parser


def _debug_environment(
    args: argparse.Namespace, selections: list[str]
) -> dict[str, str] | None:
    """The variables that `--env` sets for the test processes of a forced
    named debug run, refused before any check starts.

    A retained pass did not run with the variable, so `--env` needs `--rerun`.
    The local verification record stores each name and value, so a
    credential-shaped assignment is refused. A later assignment of one name
    replaces the earlier one, so the record states the value that the process
    received.
    """
    if args.env is None:
        return None
    command = (
        f"./adlc verify {args.slug} --debug --rerun --env NAME=VALUE <selection> ..."
    )
    if not args.rerun:
        raise StateError(
            "--env needs --rerun: a copied pass did not run with the variable, "
            "so every selected case must execute again",
            f"add --rerun: `{command}`",
        )
    if args.debug is None or not selections or args.feature is not None or args.full:
        raise StateError(
            "--env sets variables for the named cases of a `--debug --rerun` "
            "run; a derived, `--feature`, or final run takes no --env",
            f"run `{command}`",
        )
    environment: dict[str, str] = {}
    for assignment in args.env:
        name, separator, value = assignment.partition("=")
        if linear.redact_secret_shaped(assignment) != assignment:
            raise StateError(
                "an --env assignment holds text shaped like a Linear "
                "credential; the local verification record stores each --env "
                "name and value",
                "remove the assignment from --env; when the test needs the "
                "credential, set it in the shell environment or the existing env "
                "file before `./adlc`, which pytest inherits and the verification "
                "record never stores",
            )
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise StateError(
                f"--env {assignment!r} is not NAME=VALUE with a name of letters, "
                "digits, and underscores that starts with no digit",
                f"run `{command}`",
            )
        environment[name] = value
    return environment


@lru_cache(maxsize=1)
def _parser_for_commands() -> argparse.ArgumentParser:
    """Reuse the static command grammar; parse_args creates each namespace."""
    return build_parser()


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    """Run one command. `root` is the repository, defaulting to this checkout."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv[:1] == ["heavy-run"]:
        from adlc import heavy_run

        return heavy_run.main(raw_argv[1:])

    # Only this literal prefix and the pinned wrapper form have Codex prompt rules.
    if raw_argv[:2] == ["spend", "run"]:
        return _spend_run(raw_argv[2:], root)

    parser = _parser_for_commands()
    try:
        args = parser.parse_args(argv)
    except StateError as error:
        # Exit 2 is argparse's own status for wrong arguments.
        print(state.refusal(error), file=sys.stderr)
        return 2
    if root is None:
        from adlc import resolve_repo_root

        root = (
            resolve_repo_root(require_adlc=False)
            if args.command in {"init", "doctor"}
            else state.repo_root()
        )
    if args.command not in ("critic", "delegate", "child", "lead", "finish", "resolve-pass", "merge", "verify"):
        return _dispatch(args, root)
    name = args.command
    if name in ("critic", "child", "lead"):
        name += " " + args.action
    operation = events.Operation(name, args.slug, getattr(args, "request", ""))
    token = events.operation.set(operation)
    try:
        status = _dispatch(args, root)
        operation.append(root, status)
        return status
    finally:
        events.operation.reset(token)


def _spend_run(argv: list[str], root: Path | None) -> int:
    from adlc import install

    split = argv.index("--") if "--" in argv else len(argv)
    child = argv[split + 1:]
    try:
        args = _parser_for_commands().parse_args(["spend", "start", *argv[:split]])
        if not child or not child[0]:
            raise StateError("missing paid command")
    except StateError:
        # A parser error can quote child arguments when the separator is missing.
        error = StateError(
            "invalid spend run arguments",
            "use `./adlc spend run <slug> <start options> -- <command> [args...]`",
        )
        print(state.refusal(error), file=sys.stderr)
        return 2

    if root is None:
        root = state.repo_root()
    try:
        install.require_spend_run_prompts(root)
        # Dispatch releases the coordination lock after saving the admission.
        status = _dispatch(args, root)
        if status:
            return status
        sys.stdout.flush()
        os.execvpe(child[0], child, os.environ)
    except StateError as refusal:
        print(state.refusal(refusal), file=sys.stderr)
    except (OSError, ValueError):
        error = StateError(
            "the admission write or command launch failed",
            f"check `./adlc status {args.slug}` for an open reservation before another start",
        )
        print(state.refusal(error), file=sys.stderr)
    return 1


def _dispatch(args: argparse.Namespace, root: Path) -> int:
    try:
        if args.command in LOCKED_COMMANDS:
            from adlc import coordination

            path = workspace.workspace_dir(root, args.slug) / coordination.STATE_FILE
            # No assignment exists before its directory. First startup must
            # validate the worktree before the lock creates a directory.
            if path.parent.is_dir():
                with coordination.coordination_lock(path):
                    return _run(args, root)
        if args.command == "merge":
            from adlc import install, runtime, verify
            from adlc import merge as merge_operation

            if (root / ".adlc/lock").is_file() and install.lock_differs_from_local(root):
                if merge_operation.has_built_candidate(
                    root, args.slug, attempt_counted=args.attempt_counted
                ):
                    if not runtime.entered_with_lock_pin(root):
                        raise runtime.RuntimeChanged(root, use_lock_pin=True)
                    install.activate_merged_lock_pin(root, slug=args.slug)
                else:
                    install.activate_pin_if_idle(root, install.install_pin(root))
            with verify.delivery_selections():
                return _run(args, root)
        return _run(args, root)
    except StateError as error:
        events.record_reason(error.requirement or ("operator-decides" if error.operator_item else "invalid-input"))
        print(state.refusal(error), file=sys.stderr)
        return 1
    except orca_cli.BrowserError as error:
        # No raw Orca text, callback URL, or page content crosses this boundary.
        result = {
            "status": (
                "tool-unavailable"
                if error.code
                in (
                    "tool-unavailable",
                    "invalid-result",
                    "creation-uncertain",
                    "close-uncertain",
                )
                else error.code
            ),
            "operation": error.operation,
            "code": error.code,
            "actor": (
                "coordinator"
                if error.code
                in (
                    "tool-unavailable",
                    "invalid-result",
                    "creation-uncertain",
                    "close-uncertain",
                )
                else "caller"
            ),
        }
        unavailable = result["status"] == "tool-unavailable"
        result["requirement"] = "tool-unavailable" if unavailable else "saved-work-kept"
        events.record_reason(result["requirement"], outcome="tool_unavailable" if unavailable else "refused")
        print(json.dumps(result))
        return 1
    except orca_cli.OrcaError as error:
        events.record_reason("orca", outcome="tool_unavailable")
        # Orca's error names what failed and the recovery it offers; a
        # traceback would bury both.
        print(
            state.refusal(
                StateError(
                    str(error),
                    "follow Orca's recovery above, or run the same command again "
                    "once Orca answers",
                )
            ),
            file=sys.stderr,
        )
        return 1
    except (yaml.YAMLError, AttributeError, TypeError, KeyError, ValueError) as error:
        # Traceback metadata locates the defect without exception text, source
        # lines, or local values, any of which can contain credentials.
        trace = error.__traceback__
        while trace is not None and trace.tb_next is not None:
            trace = trace.tb_next
        function = trace.tb_frame.f_code.co_name if trace is not None else "unknown"
        print(
            state.refusal(
                StateError(
                    f"internal error ({type(error).__name__}) in {function}",
                    "repair the internal error in the function above, then run "
                    "the command again",
                )
            ),
            file=sys.stderr,
        )
        return 1


def _run(args: argparse.Namespace, root: Path) -> int:
    # No hook reads the resolved identity, and resolving it reads the session
    # transcript, so a hook start would pay for a value it never uses.
    if args.command == "hook":
        return _run_hook(args.event, root, args.tool, args.hook_version)

    from adlc import coordination, lead

    if args.command in ("delegate", "critic", "child"):
        result = lead.child_command(root, args.slug, args.request, args.action, supplement=getattr(args, "supplement", None)) if args.command == "child" else lead.launch_child(
            root, args.slug, role="delegate" if args.command == "delegate" else "critic",
            prompt=getattr(args, "prompt", ""), files=tuple(getattr(args, "files", ())))
        print(events.json_result(result))
        return 0

    if args.command == "lead":
        if args.action == "resume":
            result = lead.resume(root, args.slug)
        elif args.action == "status":
            result = lead.status(root, args.slug)
        elif args.action == "replace":
            result = lead.replace_terminal(
                root, args.slug, orca=orca_cli.Orca(), model=args.lead_model
            )
        elif args.action == "publish-notes":
            result = lead.publish_notes(root, args.slug)
            print(events.json_result(result))
            return 1 if result.get("status") == "blocked" else 0
        else:
            path = workspace.workspace_dir(root, args.slug) / coordination.STATE_FILE
            with coordination.coordination_lock(path):
                result = {
                    **lead.checkpoint(state.load(root, args.slug)),
                    "delivery_hold": delivery_hold.read(root, args.slug),
                }
        print(events.json_result(result))
        return 0

    if args.command == "delivery-hold":
        return _delivery_hold_command(args, root)

    # These commands change local verification or Git files before state.save.
    if args.command in ("verify", "merge", "approve", "commit", "begin"):
        if workspace.state_path(root, args.slug).is_file():
            lead.register_command(state.load(root, args.slug))
    if args.command == "orca" and args.action not in ("start", "assignment", "browser"):
        if hasattr(args, "slug") and workspace.state_path(root, args.slug).is_file():
            if lead.enabled(state.load(root, args.slug).state):
                raise StateError(
                    "a Lead feature uses its saved author rather than coordinator assignments",
                    f"run `./adlc lead resume {args.slug}`",
                )

    if args.command not in ("finish", "resolve-pass"):
        _resolve_audit_arguments(args, root)
    instant = state.now()

    if args.command == "init":
        from adlc import install

        result = install.init_checkout(
            root,
            self_mode=args.self_mode,
            subpath=args.subpath,
            version=args.version,
            requirements_url=args.requirements_url,
            requirements_sha256=args.requirements_sha256,
        )
        print(json.dumps(result, indent=2))
        return 0

    if args.command == "install":
        from adlc import install

        env_dir = install.install_pin(root)
        print(f"adlc: installed pinned environment at {env_dir}", file=sys.stderr)
        return 0

    if args.command == "doctor":
        from adlc import doctor

        report = doctor.inspect_setup(root)
        print(json.dumps(report, indent=2))
        return 0 if report["required_passed"] else 1

    if args.command == "sync":
        from adlc import install

        result = install.sync_checkout(root, orca=orca_cli.Orca(), requested=True)
        print(
            f"adlc: {result['status']} ({result.get('pin') or result.get('staged_pin')})",
            file=sys.stderr,
        )
        if result["status"] == "staged":
            print(
                f"adlc: the checkout keeps {result.get('kept_pin') or 'its release'}; "
                f"the switch waits: {'; '.join(result['reasons'])}",
                file=sys.stderr,
            )
            print(f"adlc: next (caller): {result['next']}", file=sys.stderr)
        return 0

    if args.command == "upgrade":
        from adlc import install

        result = install.upgrade_checkout(
            root,
            self_mode=args.self_mode,
            subpath=args.subpath,
            version=args.version,
            requirements_url=args.requirements_url,
            requirements_sha256=args.requirements_sha256,
            orca=orca_cli.Orca(),
        )
        print(json.dumps(result, indent=2))
        return 0

    if args.command == "worktree":
        from adlc import install

        if args.worktree_action == "setup":
            result = install.worktree_setup(root)
            print(json.dumps(result, indent=2))
            return 0
        result = install.worktree_archive(root)
        print(json.dumps(result, indent=2))
        return 0

    if args.command == "cleanup":
        from adlc import record_files

        return record_files.cleanup(root)

    if args.command == "archive":
        from adlc import archive as archive_operation

        archive_operation.run(root, args.slugs)
        return 0

    if args.command == "validate":
        if args.slug:
            state.load(root, args.slug)
        found = [
            *validate_all(root, slug="" if args.all_features else args.slug, feature=args.slug),
            *adlc_config.retired_keys(root),
        ]
        key = adlc_config.load_config(root).coordinator
        if key:
            try:
                policy.coordinator_choice(policy.load(root), **key)
            except StateError as error:
                found.append(
                    f"{adlc_config.CONFIG_PATH.as_posix()}: coordinator: {error}"
                )
        for problem in found:
            print(problem, file=sys.stderr)
        if found:
            return 1
        # A test map error otherwise surfaces only at the first record save or
        # verification of a feature.
        adlc_config.load_test_map(root)
        from adlc import reach

        if not reach.map_path(root).is_file():
            print(
                "adlc: warning: no reachability map; delivery requires every eligible unit module.",
                file=sys.stderr,
            )
        print("adlc: the records on disk are valid.")
        return 0

    if args.command == "retrospective":
        from adlc import retrospective

        print(retrospective.render(state.load(root, args.slug)), end="")
        return 0

    if args.command == "findings":
        from adlc import findings

        return findings.main(
            root,
            since=args.since,
            after_commit=args.after_commit,
            at_commit=args.at_commit,
        )

    if args.command == "kpi":
        if args.slug and (args.all_features or args.review_convergence):
            raise StateError(
                "kpi modes are mutually exclusive",
                "pass only a slug, --all, or --review-convergence",
            )
        if args.review_convergence:
            print(
                "\n".join(
                    kpi.review_convergence_lines(kpi.collect_review_convergence(root))
                )
            )
            return 0
        if args.all_features:
            print(kpi_rollup(root))
            return 0
        if not args.slug:
            raise StateError(
                "kpi reports one feature or every feature: pass a slug or --all",
                "run `./adlc kpi <slug>` or `./adlc kpi --all`",
            )
        print(kpi_report(root, args.slug))
        return 0

    if args.command == "next":
        print(_effective_next_stage(state.load(root, args.slug)).text)
        return 0

    if args.command == "status":
        ws = state.load(root, args.slug)
        # The problems are `validate`'s to print; `status` reports an invalid
        # record as it is. The call is kept for the record the validators cannot
        # read at all, where it raises and the report would be fiction: the
        # handler below refuses that with the same content-free line as every
        # other command.
        state.problems(ws)
        print(status(ws))
        return 0

    if args.command == "orca":
        from adlc import coordination, merge

        if args.action == "browser":
            state.load(root, args.slug)
            result = coordination.browser_command(
                root,
                args.slug,
                args.browser_operation,
                origin=getattr(args, "origin", ""),
                page_id=getattr(args, "page", ""),
                google_authorization=getattr(args, "google_authorization", ""),
            )
            print(
                json.dumps(result, indent=2)
                if args.json
                else yaml.safe_dump(result, sort_keys=False).rstrip()
            )
            return (
                0
                if result["status"]
                in ("available", "authorization-pending", "not-bound", "released")
                else 1
            )

        def print_result(
            result: dict[str, Any], width: float | None = None, summary: bool = False
        ) -> None:
            if args.action in ("reset", "verify-completion", "launch") and (
                result.get("action") in ("held", "blocked")
                or args.action == "verify-completion"
                and (not result.get("accepted") or result.get("execution_failure"))
            ):
                command = f"./adlc orca {args.action} {shlex.quote(args.slug)}"
                if args.action == "launch" and args.deliver:
                    command += " --deliver"
                elif args.action == "launch" and args.repair:
                    command += " --repair"
                coordination.record_recovery_refusal(root, args.slug, command)
            # Every answer names the actor of its next step (`with_actor`); an
            # answer the coordinator reads whole starts with its `summary`.
            result = (
                coordination.with_summary if summary else coordination.with_actor
            )(result, root, args.slug)
            if args.json:
                print(json.dumps(result, indent=2))
                return
            # The text form of a held answer states its reason on line 1;
            # an answer with a summary states it there. Unicode prints as it
            # is, so the summary's `held — <reason>` stays readable.
            reason = "" if summary else coordination.held_reason(result)
            if reason:
                print(f"action: held — {reason}")
                result = {
                    k: v for k, v in result.items() if k not in ("action", "reason")
                }
            print(
                yaml.safe_dump(
                    result, sort_keys=False, width=width, allow_unicode=True
                ).rstrip()
            )

        if args.action == "coordinator":
            result = coordination.coordinator(root, args.slug, orca=orca_cli.Orca())
            print_result(result)
            return 1 if result["action"] == "held" else 0

        if args.action == "record":
            print_result(
                coordination.record_coordinator(root, args.slug, orca=orca_cli.Orca())
            )
            return 0

        if args.action == "observe":
            if not args.kind or not args.note:
                raise StateError(
                    "a process note needs --kind and --note",
                    "supply both --kind and --note",
                )
            print(
                json.dumps(
                    coordination.with_actor(
                        coordination.coordinator_observe(
                            root,
                            args.slug,
                            kind=args.kind,
                            note=args.note,
                            operator=args.from_party == "operator",
                            subject=args.subject,
                        )
                    ),
                    indent=2,
                )
            )
            return 0

        if args.action == "specification-model":
            result = coordination.save_specification_selection(
                root, args.slug, need=args.need, reason=args.reason
            )
            print_result(result)
            return 0 if result["action"] == "saved" else 1

        if args.action == "question":
            result = coordination.coordinator_question(
                root,
                args.slug,
                text=args.text,
                default=args.default,
                klass=args.klass,
                decision=args.decision,
                default_accepted=args.default_accepted == "true",
                phase_action=args.phase_action,
            )
            print(json.dumps(coordination.with_actor(result), indent=2))
            return 0

        if args.action == "launch":
            if args.deliver and args.repair:
                raise StateError(
                    "--deliver and --repair cannot be combined",
                    "use `--deliver` on a closed feature or `--repair --reason '<one line>'` on an active feature",
                )
            if args.reason and not args.repair:
                raise StateError(
                    "--reason belongs to `--repair` only",
                    f"run `./adlc orca launch {args.slug} --repair --reason '<one line>'`",
                )
            result = coordination.launch(
                root,
                args.slug,
                orca=orca_cli.Orca(),
                deliver=args.deliver,
                repair=args.repair,
                reason=args.reason,
            )
            print_result(result)
            return 1 if result["action"] in ("held", "blocked") else 0

        if args.action == "switch-after-usage-limit":
            result = coordination.switch_after_usage_limit(
                root, args.slug, orca=orca_cli.Orca()
            )
            print_result(result)
            return 1 if result["action"] == "held" else 0

        if args.action == "reset":
            result = coordination.reset_stage(
                root,
                args.slug,
                orca=orca_cli.Orca(),
                reason=args.reason,
                resume=args.resume,
            )
            print_result(result)
            return 1 if result["action"] in ("held", "blocked") else 0

        if args.action == "assignment" and args.operation == "drop":
            result = coordination.drop_assignment(root, args.slug, orca=orca_cli.Orca())
            print_result(result)
            return (
                0
                if (result["dropped"] or result.get("accepted"))
                and not result.get("execution_failure")
                else 1
            )

        if args.action == "verify-completion":
            verdict = coordination.verify_completion(
                root, args.slug, orca=orca_cli.Orca()
            )
            # No YAML line is folded, so the stated bound counts every line.
            print_result(verdict.printed(), width=math.inf)
            return 0 if verdict.accepted and not verdict.execution_failure else 1

        if args.action == "intake":
            print(
                json.dumps(
                    coordination.inspect_intake(
                        root,
                        args.slug,
                        message_id=args.message,
                        inspected=args.inspected,
                    ),
                    indent=2,
                )
            )
            return 0

        if args.action == "after-wake":
            result = coordination.after_wake(root, args.slug, orca=orca_cli.Orca())
            # No YAML line is folded, so the stated bound counts every line.
            print_result(result, width=math.inf, summary=True)
            return 1 if "stopped_at" in result else 0

        if args.action in ("plan", "assignment"):
            if args.action == "plan":
                result = coordination.plan(
                    root,
                    args.slug,
                    delivery=merge.observe,
                    preconditions=orca_cli.Orca,
                )
            else:
                result = asdict(
                    coordination.DriverState.load(
                        workspace.workspace_dir(root, args.slug)
                        / coordination.STATE_FILE,
                        args.slug,
                        str(root.resolve()),
                    )
                )
            if args.action == "plan":
                # No YAML line is folded, so `head -2` keeps the whole summary.
                print_result(result, width=math.inf, summary=True)
            else:
                print_result(result)
            return 0

        if args.action == "start":
            # The title, the request, and the issue key reach a terminal, the
            # worktree's issue link, and the Linear issue.
            linear.refuse_secret_shaped(args.title, "--title")
            linear.refuse_secret_shaped(args.description, "--description")
            linear.refuse_secret_shaped(args.linear_issue, "--linear-issue")
            linear.refuse_secret_shaped(args.despite_blockers, "--despite-blockers")
            return coordination.start_feature(
                root,
                args.slug,
                orca=orca_cli.Orca(),
                title=args.title,
                description=args.description,
                linear_issue=args.linear_issue,
                base_branch=args.base_branch,
                despite_blockers=args.despite_blockers,
                stops_entry=args.stops,
                route=args.route,
                build=args.build,
                execution_mode=args.execution_mode,
                lead_model=args.lead,
                review=_optional_list(args.review),
                spec_model=args.spec_model,
                spec_harness=args.spec_harness,
                spec_effort=args.spec_effort,
                coordinator=args.coordinator,
                coordinator_model=args.coordinator_model,
                coordinator_effort=args.coordinator_effort,
                hold_delivery=args.hold_delivery,
                hold_delivery_reason=args.hold_delivery_reason,
            )

    if args.command == "regression":
        return _regression(args, root)

    if args.command == "reach":
        from adlc import reach as reach_module

        if args.action == "sync":
            updated = reach_module.sync_from_origin(root)
            print(
                "adlc: reachability map updated from origin"
                if updated
                else "adlc: reachability map already up to date (or none on origin)"
            )
            return 0
        try:
            pushed = reach_module.publish_remote(root)
        except reach_module.ReachError as error:
            raise StateError(
                str(error),
                "record a reachability map first or check origin access, then try again",
            ) from None
        print(
            f"adlc: reachability map already matches origin ({reach_module.REMOTE_REACH_REF})"
            if pushed == "unchanged"
            else f"adlc: published reachability map to origin ({reach_module.REMOTE_REACH_REF} @ {pushed[:12]})"
        )
        return 0

    if args.command == "quota":
        if args.action == "cutoff":
            if not args.clear and not 0 <= args.percent <= 100:
                raise StateError(
                    f"quota cutoff {args.percent} is outside 0 to 100",
                    "pass a whole percentage from 0 (block the pool) to 100",
                )
            cutoffs = quota.load_cutoffs()
            if args.clear:
                cutoffs.pop(args.pool, None)
            else:
                cutoffs[args.pool] = args.percent
            print(f"adlc: wrote {quota.save_cutoffs(cutoffs)}")
        print(f"adlc: operator cutoffs: {quota.cutoffs_path()}")
        for line in quota.with_active(root, quota.read()).report():
            print(f"  {line}")
        return 0

    if args.command == "approve" and args.object == "merge":
        from adlc import merge as merge_operation

        lines = merge_operation.answer(
            state.load(root, args.slug),
            prepared=args.prepared,
            answer=args.answer,
            summary=args.summary,
            reason=args.reason,
            full_run=args.full_run,
        )
        print("\n".join(lines))
        return 0

    if args.command == "merge":
        from adlc import merge as merge_operation

        ws = state.load(root, args.slug)
        if args.attempt_counted and not args.continuation:
            raise StateError(
                "a counted child command needs its saved continuation",
                "restart the outer merge command; its approval remains",
            )
        if not args.attempt_counted:
            merge_operation.record_attempt(ws)
        if args.execute:
            if not (args.source and args.target and args.open_failure and args.summary):
                raise StateError(
                    "--execute delivers one approved prepare result: pass --source, "
                    "--target, and --open-failure from it, and --summary for the "
                    "completion",
                    f"run `./adlc merge {args.slug}`: after a saved go it checks "
                    "and delivers without --execute",
                )
            done = merge_operation.execute(
                ws,
                source=args.source,
                target=args.target,
                open_failure=args.open_failure,
                summary=args.summary,
                continuation=args.continuation,
                candidate=args.attempt_counted,
                stop_after_push=args.stop_after_push,
            )
            if done.merge_commit and not args.attempt_counted:
                lead.update_card(ws, delivered=True)
            print(json.dumps(done.to_dict()) if args.json else "\n".join(done.lines))
            return 1 if done.retryable else 0
        if args.stop_after_push:
            raise StateError(
                "--stop-after-push belongs to --execute",
                f"run `./adlc merge {args.slug}` to prepare or deliver",
            )
        if args.source or args.target or args.open_failure or args.summary:
            raise StateError(
                "--source, --target, --open-failure, and --summary belong to --execute",
                f"run `./adlc merge {args.slug}` to prepare",
            )
        if args.delivery_operation != "prepare" and not args.continuation:
            raise StateError(
                "a delivery continuation requires its saved invocation",
                "run the outer merge command",
            )
        if not args.attempt_counted:
            outcome = merge_operation.deliver(ws)
            if isinstance(outcome, merge_operation.Executed):
                if outcome.merge_commit:
                    lead.update_card(ws, delivered=True)
                print(
                    json.dumps(outcome.to_dict())
                    if args.json
                    else "\n".join(outcome.lines)
                )
                return 1 if outcome.retryable else 0
            prepared = outcome
        else:
            prepared = merge_operation.prepare(
                ws, continuation=args.continuation, operation=args.delivery_operation
            )
        if not prepared.eligible and not prepared.delivered:
            held_delivery = (
                not prepared.already_merged
                and delivery_hold.read(root, args.slug) is not None
            )
            reason = (
                "delivery-authorized"
                if held_delivery
                else "review-covers-delivery"
                if any("review" in text for text in prepared.problems)
                else "delivered-revision-checked"
                if prepared.verification or prepared.evidence
                else "delivery-authorized"
            )
            events.record_reason(reason)
            if args.json:
                print(json.dumps({**json.loads(prepared.as_json()), "requirement": reason}))
            else:
                print(f"adlc: [{reason}]", file=sys.stderr)
                print("\n".join(prepared.lines()))
            return 1
        if (
            prepared.delivered and not prepared.problems
            and not prepared.conflicts and not args.attempt_counted
        ):
            lead.update_card(ws, delivered=True)
        print(prepared.as_json() if args.json else "\n".join(prepared.lines()))
        return 0 if prepared.eligible or prepared.delivered else 1

    if args.command == "commit":
        from adlc import commit as commit_operation

        ws = state.load(root, args.slug)
        result = commit_operation.run(
            ws, paths=tuple(args.paths or ()), message=args.message
        )
        print(result.as_json() if args.json else "\n".join(result.lines()))
        return 0

    if args.command == "verify":
        from adlc import verify

        if args.selections and args.debug is None:
            raise StateError(
                "a selection names cases of a debug run, and this command has "
                "no --debug",
                f"run `./adlc verify {args.slug} --debug <selection> ...`",
            )
        selections = [*(args.debug or []), *args.selections]
        ws = state.load(root, args.slug)
        if args.base is not None:
            if (
                args.debug is None
                or args.feature is not None
                or args.keyword
                or args.marker
                or args.full
                or args.rerun
                or args.env is not None
            ):
                raise StateError(
                    "--base proves the named failed cases at the base commit, so "
                    "it combines only with --debug and node IDs; it takes no "
                    "derived selection, narrow, variable, or final-run option",
                    f"run `./adlc verify {args.slug} --debug --base <node-id> ...` "
                    "with the failed cases",
                )
            report = verify.run_base_cases(ws, [*selections, *args.base])
            print(verify.render(report))
            return 0 if report.passed else 1
        environment = _debug_environment(args, selections)
        if args.debug is None:
            if args.feature is not None:
                raise StateError(
                    "--feature selects debug evidence for a code critic",
                    f"run `./adlc verify {args.slug} --debug --feature "
                    "[<test module> ...]`",
                )
            if args.keyword or args.marker:
                raise StateError(
                    "-k and -m narrow a debug selection and name no case of their own",
                    f"run `./adlc verify {args.slug} --debug [<node-id> ...]` "
                    "with the expression",
                )
            report = verify.run_with_wait(ws, rerun=args.rerun, full=args.full)
        else:
            feature = args.feature is not None
            if args.full or (args.rerun and not feature and not selections):
                raise StateError(
                    "--debug records debug evidence, which no final check "
                    "accepts, so it takes no --full; it takes --rerun only "
                    "with named cases or --feature, because a derived run "
                    "selects the cases of the change and is never forced",
                    f"run `./adlc verify {args.slug} --debug --rerun <selection> "
                    f"...`, `./adlc verify {args.slug} --debug`, or "
                    f"`./adlc verify {args.slug} --full`, one at a time",
                )
            report = verify.run_debug_cases(
                ws,
                [*selections, *(args.feature or [])],
                args.keyword,
                args.marker,
                feature=feature,
                rerun=args.rerun,
                environment=environment,
            )
            if report is None:
                return 0
        print(verify.render(report))
        return 0 if report.passed else 1

    if args.command == "brief":
        ws = state.load(root, args.slug)
        stage = args.stage or _derived_stage(ws)
        print(_brief(root, ws, stage, args))
        return 0

    if args.command == "timeline":
        return timeline.run_cli(root, check=args.check)

    if args.command == "begin":
        return _begin(args, root, instant)

    if args.command == "task":
        return _task(args, root)

    if args.command == "observe":
        for line in observe(
            state.load(root, args.slug),
            instant,
            kind=args.kind,
            note=args.note,
            operator=args.from_party == "operator",
            tool=args.note_tool,
            subject=args.subject,
        ):
            print(f"adlc: {line}")
        return 0

    ws = state.load(root, args.slug)
    if args.command in ("finish", "resolve-pass"):
        run = lifecycle.open_run(ws.state)
        _resolve_audit_arguments(
            args,
            root,
            run=run,
            stage="resolve"
            if args.command == "resolve-pass"
            else str((run or {}).get("stage") or ""),
        )
    writer = None
    if args.command in {
        "wait",
        "finish",
        "resolve-pass",
        "present",
        "phase",
    } or (args.command == "question" and args.action == "add"):
        from adlc import coordination

        bound = coordination.assignment_writer(ws)
        writer = bound[1] if bound else None
    if args.command == "finish":
        applied = finish(
            ws,
            instant,
            tool=args.tool,
            model=args.model,
            provider=args.provider,
            effort=args.effort,
            verdict=args.verdict,
            notes=args.notes,
            risk=args.risk,
            declared=_document_arguments(args.document),
            phases=_identifiers(args.phases),
            review=args.review,
            boundary=args.boundary,
            operator_words=args.operator_words,
            end_trial=args.end_trial,
            acknowledge_untried=args.acknowledge_untried,
            acknowledge_defects=args.acknowledge_defects,
            writer=writer,
        )
    elif args.command == "resolve-pass":
        linear.refuse_secret_shaped(args.summary, "--summary")
        applied = resolve_pass(
            ws,
            instant,
            reviews=_identifiers(args.reviews),
            outcome=args.outcome,
            summary=args.summary,
            tool=args.tool,
            model=args.model,
            provider=args.provider,
            effort=args.effort,
            phases_added=_identifiers(args.phases_added),
            remaining=tuple(args.remaining),
            blocked=_owner_pairs("--blocked", args.blocked, "D", "decision"),
            operator_question=_owner_pairs(
                "--operator-question", args.operator_question, "Q", "question"
            ),
            writer=writer,
        )
    elif args.command == "wait":
        applied = (
            open_wait(
                ws,
                args.kind,
                args.reason,
                instant,
                writer=writer,
                part=args.part,
                trial_report=args.trial_report,
                retain_parts=tuple(args.retain_part),
            )
            if args.action == "open"
            else close_wait(
                ws,
                args.kind,
                instant,
                disposition=args.disposition,
                operator_words=args.operator_words,
                reason=args.reason,
            )
        )
    elif args.command == "workflow":
        applied = []
        if args.route or args.stops:
            applied += set_workflow(
                ws, instant, route=args.route, stops_entry=args.stops
            )
        if args.review is not None:
            applied += set_runners(ws, instant, review=_optional_list(args.review))
        if not applied:
            raise StateError(
                "no workflow choice supplied", "pass --route, --stops, or --critic"
            )
    elif args.command == "design-decision":
        applied = design_decision(ws, instant, args.named)
    elif args.command == "hold":
        applied = add_read_point(ws, instant)
    elif args.command == "operator-hold":
        applied = operator_hold(ws, instant, release=args.release, by=args.by)
    elif args.command == "confirm":
        applied = confirm(ws, instant)
    elif args.command == "risk":
        applied = set_risk(ws, instant, args.risk)
    elif args.command == "approve":
        if args.prepared or args.summary or args.full_run:
            raise StateError(
                "--prepared, --summary, and --full-run belong to --object merge",
                "name the merge object",
            )
        applied = (
            ["Explain — keep pending: no approval was recorded"]
            if args.answer == "explain"
            else approve(ws, instant, answer=args.answer, reason=args.reason)
        )
    elif args.command == "present":
        applied = present(
            ws, instant, dispatched=args.dispatched, tool=args.tool, writer=writer
        )
    elif args.command == "pause":
        applied = pause(ws, instant)
    elif args.command == "phase":
        if args.action == "start":
            applied = start_phase(ws, args.phase, instant, writer=writer)
        elif args.action == "end":
            applied = end_phase(ws, args.phase, instant, args.notes, writer=writer)
        else:
            applied = dispose_phase(
                ws,
                instant,
                args.phase,
                status="cancelled" if args.action == "cancel" else "transferred",
                reason=args.decision,
                by=args.by,
                destination=getattr(args, "destination", ""),
            )
    elif args.command == "decide":
        applied = _decide(ws, args, instant)
    elif args.command == "spend":
        applied = _spend(ws, args, instant)

    elif args.command == "question":
        applied = (
            add_question(
                ws, args.question, klass=args.klass, default=args.default, writer=writer
            )
            if args.action == "add"
            else answer_question(
                ws,
                instant,
                args.id,
                decision=args.decision,
                by=args.by,
                review=args.review,
                default_accepted=(
                    None
                    if not args.default_accepted
                    else args.default_accepted == "true"
                ),
                phase_action=args.phase_action,
            )
        )
    elif args.command == "amend":
        if args.action == "add":
            applied = add_amendment(
                ws,
                instant,
                document=args.document,
                section=args.section,
                current=args.current,
                intended=args.intended,
                effect=args.effect,
            )
        elif args.action == "edit":
            applied = edit_amendment(
                ws,
                args.id,
                section=args.section,
                current=args.current,
                intended=args.intended,
                effect=args.effect,
            )
        else:
            applied = ship_amendment(ws, args.id, args.shipped_in)
    elif args.command == "stops":
        applied = set_stops(
            ws,
            instant,
            hold_after=_optional_list(args.hold_after),
            hold_before=_optional_list(args.hold_before),
            ask_severity=_optional_list(args.ask_severity),
            ask_classes=_optional_list(args.ask_classes),
            ask_on_defer_or_reject_from=args.ask_on_defer_or_reject_from,
            ask_question_classes=_optional_list(args.ask_question_classes),
        )
    elif args.command == "runners":
        applied = set_runners(
            ws,
            instant,
            build=args.build,
            review=_optional_list(args.review),
            spec_model=args.spec_model,
            spec_effort=args.spec_effort,
            plan_model=args.plan_model,
            plan_effort=args.plan_effort,
            review_model=args.review_model,
            review_effort=args.review_effort,
            review_reason=args.review_reason,
            clear_review_model=args.clear_review_model,
            light_model=args.light_model,
            light_effort=args.light_effort,
            stage=args.stage,
            harness=args.harness,
            model=args.model,
            effort=args.effort,
            clear_stage=args.clear_stage,
            coordinator=args.coordinator,
            coordinator_model=args.coordinator_model,
            coordinator_effort=args.coordinator_effort,
        )
    elif args.command == "complexity":
        applied = set_complexity(ws, instant, args.value)
    elif args.command == "link":
        applied = link(ws, instant, args.url)
    else:  # pragma: no cover - argparse rejects an unknown command first
        raise StateError(
            f"unknown command {args.command!r}",
            "run `./adlc --help` for the commands `./adlc` has",
        )

    if args.command in {"approve", "confirm"} or (
        args.command == "question" and args.action == "answer"
    ):
        applied += operator_record.copy_to(ws)
    state.save(ws)
    if args.command == "spend" and args.action == "end":
        # After the save: a failed save leaves the row open, so its stop stays.
        applied += spending.clear_stop(ws, args.paid_run)
    operator_record.mark_copied(ws)
    if args.command == "operator-hold":
        applied += commit_operator_hold(ws, release=args.release)
        if args.release and args.by == "author":
            # After the commit: the woken coordinator checks the committed
            # workspace of the completion it accepted.
            operator_record.release_wake(ws.root, ws.slug, instant)
    if args.command == "question" and args.action == "add":
        from adlc import coordination

        coordination.bind_assignment_work(
            ws, writer, question=ws.state["open_questions"][-1]["id"]
        )
    for line in applied:
        print(f"adlc: {line}")
    if args.command == "link":
        # Two writes, so a failed naming does not skip the start move.
        failed = [
            _post_linear(lambda orca: linear.name_feature(orca, ws)),
            _post_linear(lambda orca: linear.start_issue(orca, ws)),
        ]
        return 1 if any(failed) else 0
    if args.command == "finish" and (root / ".adlc").is_dir():
        from adlc import install

        install.release_lease_if_idle(root, slug=ws.slug, orca=orca_cli.Orca())
    if args.command in {"finish", "resolve-pass"} and ws.state.get("task"):
        if args.command == "finish":
            completed = ws.state["history"][-1]
            stage = str(completed["stage"])
        else:
            completed = max(
                (
                    result
                    for entry in ws.state["history"]
                    for result in entry.get("resolution", [])
                ),
                key=lambda result: result["seq"],
            )
            stage = "resolve"
        if stage == "close":
            next_step = (
                "delivery held until external release"
                if delivery_hold.read(ws.root, ws.slug) is not None
                else "merge after operator approval"
            )
        else:
            next_step = workflow_rules.derive_next(ws.state)
        return _post_linear(
            lambda orca: linear.post_stage(
                orca, ws, stage=stage, entry=completed, next_step=next_step
            ), ws=ws
        )
    return 0


def _post_linear(write: Any, *, ws: Workspace | None = None) -> int:
    """Only a completion post follows a saved stage and retries its progress."""
    try:
        lines = write(linear.client())
    except StateError as error:
        if ws is None:
            events.record_reason("linear-sync")
            print(state.refusal(error), file=sys.stderr)
        else:
            events.record_reason("linear-sync", outcome="saved_external_error")
            recovery = error.next_action or "The next completion retries missing progress comments."
            if ws.state.get("execution_mode") == "lead":
                recovery += f" For pending observations run ./adlc lead publish-notes {ws.slug}."
            actor = f"operator, {error.operator_item}" if error.operator_item else "caller"
            print(f"adlc: saved the local record. Linear sync failed. {error}\n"
                  f"adlc: next ({actor}): {recovery}", file=sys.stderr)
        return 1
    for line in lines:
        print(f"adlc: Linear: {line}")
    return 0


def _delivery_hold_command(args: argparse.Namespace, root: Path) -> int:
    """Attach, inspect, or release a feature's persistent non-operator delivery hold."""
    if args.release and args.status:
        raise StateError(
            "--release and --status cannot be combined",
            "choose one delivery-hold action",
        )
    if args.reason and (args.release or args.status):
        raise StateError(
            "--reason belongs only to attaching a delivery hold",
            "omit --reason with --release or --status",
        )
    if args.status:
        hold = delivery_hold.read(root, args.slug)
        payload = {
            "slug": args.slug,
            "active": hold is not None,
            "since": hold["since"] if hold is not None else None,
            "reason": hold["reason"] if hold is not None else "",
        }
        if args.json:
            print(json.dumps(payload, indent=2))
        elif hold is not None:
            since = timeline._display_instant(str(hold["since"]))
            suffix = f" ({hold['reason']})" if hold["reason"] else ""
            print(f"delivery hold: active since {since}{suffix}")
        else:
            print("delivery hold: none")
        return 0
    if args.release:
        changed = delivery_hold.release(root, args.slug)
        payload = {"slug": args.slug, "active": False, "changed": changed}
        if args.json:
            print(json.dumps(payload, indent=2))
        elif changed:
            print(f"adlc: released delivery hold on {args.slug}")
        else:
            print(f"adlc: no delivery hold is active on {args.slug}")
        return 0
    hold, changed = delivery_hold.acquire(root, args.slug, reason=args.reason)
    payload = {
        "slug": args.slug,
        "active": True,
        "changed": changed,
        "since": hold["since"],
        "reason": hold["reason"],
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        suffix = f" ({hold['reason']})" if hold["reason"] else ""
        verb = "delivery hold active" if changed else "delivery hold already active"
        print(f"adlc: {verb} on {args.slug}{suffix}")
    return 0


def _regression(args: argparse.Namespace, root: Path) -> int:
    """`./adlc regression run|status`: the batch run of the default branch."""
    from adlc import regression

    if args.action == "status":
        print("\n".join(regression.status(root)))
        return 0
    code, lines = regression.run(root)
    print("\n".join(lines))
    return code


def _classification_options(parser: argparse.ArgumentParser) -> None:
    """The one `Area` and one `Kind` every filed or classified issue carries."""
    parser.add_argument(
        "--area",
        required=True,
        help="where the change lands (validated against `.adlc/config.yml` when configured)",
    )
    parser.add_argument(
        "--kind",
        required=True,
        help="what sort of change it is (validated against `.adlc/config.yml` when configured)",
    )


def _task(args: argparse.Namespace, root: Path) -> int:
    """The two reads, the classification, the owner search, the follow-up, the
    evidence on an owner, and the completion write on the feature's Linear
    issue."""
    ws = state.load(root, args.slug)
    body = ""
    if args.action in ("follow-up", "evidence"):
        body = (
            sys.stdin.read()
            if args.body_file == "-"
            else Path(args.body_file).read_text(encoding="utf-8")
        )
    if args.action == "follow-up":
        linear.refuse_secret_shaped(args.title, "--title")
        linear.refuse_secret_shaped(body, "--body-file")
        return _post_linear(
            lambda orca: linear.follow_up(
                orca,
                ws,
                title=args.title,
                body=body,
                priority=args.priority,
                area=args.area,
                kind=args.kind,
            )
        )
    if args.action == "classify":
        return _post_linear(
            lambda orca: linear.classify(orca, ws, area=args.area, kind=args.kind)
        )
    if args.action == "evidence":
        return _post_linear(
            lambda orca: linear.add_evidence(orca, ws, args.issue, body)
        )
    if args.action == "owners":
        for line in linear.owner_candidates(linear.client(), ws, args.query):
            print(line)
        return 0
    if args.action == "merged":
        from adlc import lead, merge

        linear.refuse_secret_shaped(args.summary, "--summary")
        for line in merge.complete(ws, summary=args.summary):
            print(f"adlc: {line}")
        lead.update_card(ws, delivered=True)
        return 0
    if args.action == "read" and getattr(args, "save", False):
        path, lines = linear.save_request_snapshot(
            linear.client(), ws, captured_at=state.now()
        )
        for line in lines:
            print(line)
        print(f"adlc: saved {path.relative_to(ws.root).as_posix()}")
        return 0
    reader = linear.read_request if args.action == "read" else linear.read_feedback
    for line in reader(linear.client(), ws):
        print(line)
    return 0


def _resolve_audit_arguments(
    args: argparse.Namespace,
    root: Path,
    *,
    run: dict[str, Any] | None = None,
    stage: str = "",
) -> None:
    """Measure the identity for every tool; explicit arguments are the fallback.

    `--provider` is never taken: the policy attributes the provider from the
    effective model's family, so a typed provider is exactly the free text the
    record stopped trusting. A note says so when one is passed.
    """
    if not hasattr(args, "tool"):
        return
    if getattr(args, "provider", ""):
        print(
            "adlc: --provider is ignored; the policy attributes the provider "
            "from the model",
            file=sys.stderr,
        )
    explicit = (
        runtime_identity.RuntimeIdentity(
            getattr(args, "model", "") or runtime_identity.UNKNOWN,
            runtime_identity.UNKNOWN,
            getattr(args, "effort", "") or runtime_identity.UNKNOWN,
        )
        if getattr(args, "model", "") or getattr(args, "effort", "")
        else None
    )
    resolved = runtime_identity.resolve(
        root, args.tool, explicit=explicit, run=run, stage=stage
    )
    args.model = resolved.identity.model
    args.provider = resolved.identity.provider
    args.effort = resolved.identity.effort
    args.identity_source = resolved.source


def _decide(ws: Workspace, args: argparse.Namespace, instant: str) -> list[str]:
    if args.phase_answer:
        if (
            any(
                (
                    args.question,
                    args.risk_acceptance,
                    args.decision,
                    args.by,
                    args.klass,
                    args.review,
                    args.promoted,
                    args.default,
                    args.default_accepted,
                )
            )
            or not args.phase_action
        ):
            raise StateError(
                "--phase-answer takes only --phase-action",
                "fill the existing answer with --phase-answer D<n> --phase-action <action>",
            )
        return normalize_phase_answer(ws, args.phase_answer, args.phase_action)
    if not args.decision or not args.by:
        raise StateError(
            "a new decision requires --decision and --by",
            "record the actual answer and its decider",
        )
    if args.risk_acceptance:
        if args.phase_action or args.default or args.default_accepted:
            raise StateError(
                "risk acceptance takes no phase metadata",
                "record risk acceptance separately",
            )
        if args.question:
            raise StateError(
                "a risk acceptance states its own fixed question; drop --question",
                "run the same command again without --question",
            )
        if args.klass and args.klass != "security":
            raise StateError(
                "a risk acceptance is a security decision; it takes no other class",
                "run the same command again without --class",
            )
        return accept_risk(
            ws,
            instant,
            review_stage=args.risk_acceptance,
            decision=args.decision,
            by=args.by,
        )
    if not args.question:
        raise StateError(
            "a decision states the question it answers: pass --question",
            "run the same command again with --question <the question answered>",
        )
    # A default the agent records is engineering-local unless it says otherwise,
    # because that is the only class it may take alone; a user decision states
    # its class, since the class is the reason the question reached them.
    klass = args.klass
    if not klass:
        if args.by == "user":
            raise StateError(
                "a user decision states what it is about: pass --class "
                f"with one of {lifecycle.DECISION_CLASSES}",
                "run the same command again with --class",
            )
        klass = lifecycle.AGENT_CLASS
    return decide(
        ws,
        instant,
        question=args.question,
        decision=args.decision,
        by=args.by,
        klass=klass,
        review=args.review,
        promoted=args.promoted,
        default=args.default,
        default_accepted=(
            None if not args.default_accepted else args.default_accepted == "true"
        ),
        phase_action=args.phase_action,
    )


def _spend(ws: Workspace, args: argparse.Namespace, instant: str) -> list[str]:
    if args.action == "start":
        return spending.start(
            ws,
            instant,
            item_id=args.item,
            kind=args.kind,
            basis=args.basis,
            outside_usd=args.outside_usd,
            units=args.units,
            calls=args.calls,
            account=args.account,
            target=args.target,
            harness=args.harness,
            model=args.model,
        )
    if args.action == "end":
        return spending.end(
            ws,
            instant,
            args.paid_run,
            units=args.units,
            calls=args.calls,
            usd=args.usd,
            unknown=args.unknown,
            evidence=args.evidence,
        )
    binding = spending.authorization(
        ws,
        question=args.question,
        decision=args.decision,
        additional_usd=args.additional_usd,
        default_accepted=args.default_accepted == "true",
    )
    applied = answer_question(
        ws,
        instant,
        args.question,
        decision=args.decision.strip(),
        by="user",
        review=_current_review(ws),
        default_accepted=args.default_accepted == "true",
    )
    decision = ws.state["decisions"][-1]
    decision["spending"] = binding
    return [
        *applied,
        f"{decision['id']} adds USD {binding['additional_usd']} to this feature",
    ]


def _identifiers(value: str) -> tuple[str, ...]:
    """A comma-separated list of ids or paths, without the empty pieces."""
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _owner_pairs(
    option: str, values: list[str], letter: str, noun: str
) -> tuple[tuple[str, str], ...]:
    """`--blocked F11=D16` or `--operator-question F11=Q3` as `(finding, id)` pairs."""
    pairs: list[tuple[str, str]] = []
    for value in values:
        finding, separator, owner = value.partition("=")
        if (
            not separator
            or not lifecycle.finding_decision_id(f"Decision for {finding.strip()}")
            or not re.fullmatch(rf"{letter}[1-9][0-9]*", owner.strip())
        ):
            raise StateError(
                f"{option} {value!r} is not <finding>=<{noun}>, such as F11={letter}16",
                f"pass {option} with a finding id and the id of a {noun}"
                + (" with decided_by user" if letter == "D" else " that is open"),
            )
        pairs.append((finding.strip(), owner.strip()))
    if len({finding for finding, _ in pairs}) != len(pairs):
        raise StateError(
            f"{option} names a finding twice in {values}",
            f"pass {option} once for each finding",
        )
    return tuple(pairs)


def _optional_list(value: str | None) -> tuple[str, ...] | None:
    """`_identifiers` for an option that may be absent; an empty string is an
    explicit empty list, which is how an override clears a rule."""
    return None if value is None else _identifiers(value)


def _document_arguments(values: list[str]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for value in values:
        key, separator, path = value.partition("=")
        if not separator or not key:
            raise StateError(
                f"--document {value!r} is not KEY=PATH",
                "pass --document KEY=PATH, for example "
                "--document plan=<features_dir>/<slug>/plan.md",
            )
        parsed[key] = path
    return parsed


def _begin(args: argparse.Namespace, root: Path, instant: str) -> int:
    from adlc import brief, coordination, lead

    startup = coordination.DriverState.load(
        workspace.workspace_dir(root, args.slug) / coordination.STATE_FILE, args.slug, str(root)
    ).start
    if startup.get("execution_mode") == "lead" and not workspace.state_path(root, args.slug).is_file():
        raise StateError("claim the saved Lead before opening its first run", f"run `./adlc lead resume {args.slug}`")
    if (root / ".adlc").is_dir():
        from adlc import install

        install.release_lease_if_idle(root, slug=args.slug, orca=orca_cli.Orca())
    created = adopted = False
    try:
        ws = state.load(root, args.slug)
    except StateError:
        ws = state.create(root, args.slug, instant)
        adopted = ws.directory.is_dir()
        if args.stage != stops.for_record(ws.state).first_stage():
            raise
        created = True

    repair = bool(getattr(args, "repair", False))
    if args.stage == "next":
        derived = _effective_next_stage(ws)
        if derived.stage:
            stage = derived.stage
            if derived.repair:
                repair = True
        else:
            stage = _derived_stage(ws)
    else:
        stage = args.stage

    if lead.enabled(ws.state) and stage in workflow_rules.CRITIC_STAGES:
        raise StateError("the Lead launches its independent critic through the child boundary", f"run `./adlc critic launch {ws.slug}`")

    if repair:
        if stage != "implement":
            raise StateError(
                "--repair belongs to `begin implement` only",
                f"run `./adlc begin implement {ws.slug} --repair --tool {args.tool}`",
            )
        if not ws.state.get("history"):
            raise StateError(
                "a post-acceptance repair requires at least one completed stage in history",
                f"open the first stage with `./adlc begin specification {ws.slug} --tool {args.tool}`",
            )
        if ws.state.get("status") == "closed":
            raise StateError(
                f"{ws.slug} is closed; post-acceptance non-close repair applies "
                "only to an active feature",
                f"use `./adlc merge {ws.slug}` or `./adlc orca launch {ws.slug} --deliver` on a closed feature",
            )
        if args.target:
            raise StateError(
                "--repair takes no --target phase or plan path",
                f"run `./adlc begin implement {ws.slug} --repair --tool {args.tool}`",
            )

    from adlc import coordination

    bound = coordination.assignment_writer(ws, bind_native=True)
    writer = bound[1] if bound else None

    if args.title:
        linear.refuse_secret_shaped(args.title, "--title")
        ws.state["title"] = args.title
    if not ws.state.get("history") and not str(ws.state.get("title") or "").strip():
        raise StateError(
            "the first begin needs a feature title in the author's own words",
            "pass `--title` with the feature's name in your own words and run the same begin again",
        )

    frozen = 0
    # A settled inventory is the closed cycle's, so the reopened record's
    # first freeze-stage begin replaces it from the new reviewed plan.
    if (
        not repair
        and stage in lifecycle.INVENTORY_FREEZE_STAGES
        and (
            not lifecycle.has_inventory(ws.state)
            or lifecycle.settled_inventory(ws.state)
        )
        and (ws.state.get("documents") or {}).get("plan")
    ):
        frozen = freeze_inventory(ws)

    target = (
        brief.Target("post-acceptance repair", True)
        if repair
        else brief.resolve_target(ws, stage, args.target)
    )
    refusals = lifecycle.crossing_problems(ws.state, stage, repair=repair)
    pending_questions = [
        q
        for q in ws.state.get("open_questions") or []
        if q.get("class") in ("product", "security")
    ]
    if pending_questions:
        refusals.append(
            "mandatory questions remain open: "
            + "; ".join(f"{q['id']}: {q['question']}" for q in pending_questions)
            + "; answer through the existing question or risk-acceptance path before dependent work"
        )
    refusals += lifecycle.repeat_problems(ws.state, stage, target.phases)
    if (
        not repair
        and stage in execution.PHASED_RUN_STAGES
        and lifecycle.has_inventory(ws.state)
        and not target.phases
    ):
        refusals.append(
            f"no phase is due for {stage}: every implemented phase already has a "
            f"later {stage}"
            if stage != "implement"
            else "no required phase is pending: every obligation is implemented"
        )
        refusals.append(
            "pass an explicit --target naming the phase ids to "
            + ("re-review" if stage != "implement" else "re-implement")
        )
    if confirmation_unanswered(ws.state):
        refusals.append(
            "the confirmation is owed: the operator confirms the complexity and "
            "the workflow before the next stage runs at them; record the answer "
            f"with `./adlc confirm {ws.slug}`"
        )
    if approval_owed(ws.state):
        refusals.append(
            f"the approval is owed: {approval_subject(ws)}; record the operator's "
            f"answer with `./adlc approve {ws.slug} --answer go`, or `--answer "
            "stop --reason '<the operator's words>'`"
        )
    if stage == "resolve" and not workflow_rules.open_reviews(ws.state):
        refusals.append(
            "no review is open, so there is nothing to resolve: a resolve run "
            "without a review would end in a pass recorded under none"
        )
    if refusals:
        raise StateError(
            "refusing to open the run:\n  " + "\n  ".join(refusals),
            "correct each refusal above; nothing was opened, so the record is "
            "unchanged",
        )
    imported = _import_start_selection(ws, stage, instant)
    applied = imported + start(
        ws,
        stage,
        args.tool,
        instant,
        target.phases,
        _identifiers(target.text) if stage == "resolve" else (),
        writer=writer,
        repair=repair,
        identity=runtime_identity.RuntimeIdentity(
            args.model, args.provider, args.effort
        ),
    )
    # Startup runs with the run row in place, so the one intermediate save it
    # makes (the create marker) is a valid record.
    applied = _startup(ws, args, stage, created, instant) + applied
    if stage == stops.SPECIFICATION:
        applied += _capture_request_snapshot(ws, args, instant)
    if stage == stops.SPECIFICATION and not ws.state.get("history"):
        applied += _start_workflow(ws, instant, args)
    if frozen:
        applied.insert(0, f"froze {frozen} plan phase(s) as completion obligations")
    if adopted:
        applied.insert(
            0,
            f"adopted {ws.directory.relative_to(root)} and kept its files; created "
            f"{ws.path.relative_to(root)} from the template",
        )
    elif created:
        applied.insert(0, f"created {ws.path.relative_to(root)} from the template")
    ws.state["updated"] = instant
    state.save(ws)
    from adlc import coordination

    coordination.bind_assignment_work(ws, writer)
    if (root / ".adlc").is_dir():
        from adlc import install

        install.acquire_lease(
            root,
            slug=ws.slug,
            branch=str(ws.state.get("branch") or ""),
            assigned_tool=str(args.tool or ""),
            open_stage=stage,
            open_tool=str(args.tool or ""),
        )
        install.remember_manual_run(root, ws, str(args.tool or ""))
    print(_brief(root, ws, stage, args, applied=applied, target=target))
    return 0


def _import_start_selection(ws: Workspace, stage: str, instant: str) -> list[str]:
    """Import saved start choices once, preserving later operator corrections."""
    if stage != stops.SPECIFICATION or ws.state.get("history"):
        return []
    from adlc import coordination

    request = coordination.DriverState.load(
        ws.directory / coordination.STATE_FILE, ws.slug, str(ws.root)
    ).start
    applied: list[str] = []
    current = policy.runners_of(ws.state)
    for selected_stage, value in (request.get("stages") or {}).items():
        if selected_stage not in current.stages:
            applied += set_runners(
                ws,
                instant,
                stage=selected_stage,
                harness=value["tool"],
                model=value["model"],
                effort=value["effort"],
                source="explicit start --spec-harness",
            )
    if "review" in request and "review" not in (ws.state.get("runners") or {}):
        applied += set_runners(
            ws,
            instant,
            review=tuple(request["review"]),
            source="explicit start --review",
        )
    if request.get("build") and not current.build and not current.excluded:
        source = str(request.get("build_source") or "saved start request")
        counts = request.get("build_counts")
        if counts is not None:
            source += f"; last 10 feature counts: {counts}"
        applied += set_runners(
            ws,
            instant,
            build=request["build"],
            source=source,
            by="user" if request.get("build_source") == "explicit --build" else "agent",
        )
    if request.get("specification") and current.specification is None:
        selected = policy.ModelSelection(**request["specification"])
        if selected.need:
            # The coordinator judged the need, so the decision is the agent's
            # and carries the reason; no issue text is part of it.
            applied += set_runners(
                ws,
                instant,
                specification=selected,
                source=f"{selected.source}; need: {selected.need}; reason: "
                + str(request.get("specification_reason") or ""),
                by="agent",
            )
        else:
            applied += set_runners(
                ws,
                instant,
                spec_model=selected.model,
                spec_effort=selected.effort,
                source="explicit start --spec-model",
            )
    if request.get("coordinator") and current.coordinator is None:
        chosen = request["coordinator"]
        applied += set_runners(
            ws,
            instant,
            coordinator=chosen["tool"],
            coordinator_model=chosen["model"],
            coordinator_effort=chosen["effort"],
            source="explicit start --coordinator",
        )
    for part in ("route", "stops"):
        value = stops.route_value(request) if part == "route" else request.get(part)
        current = ws.state.get("workflow") or {}
        held = stops.route_value(current) if part == "route" else current.get(part)
        if not value or held:
            continue
        applied += set_workflow(
            ws,
            instant,
            **{"stops_entry" if part == "stops" else part: value},
            by="user",
            source=f"explicit start --{part}",
        )
    return applied


def _startup(
    ws: Workspace, args: argparse.Namespace, stage: str, created: bool, instant: str
) -> list[str]:
    """The one startup order of a feature's first stage: identity, workspace,
    branch, task. Every step is idempotent, so a rerun after a partial setup
    resumes without a duplicate.

    The first stage is the specification, which every workflow runs first. A
    rerun is any begin of that stage on a workspace with no history entry yet;
    a feature with history skips all of this, because its branch, base, and
    task were settled then.
    """
    if stage != stops.for_record(ws.state).first_stage() or ws.state.get("history"):
        if getattr(args, "base_branch", ""):
            try:
                workspace.selected_branch_name(
                    ws.root, ws.state, explicit=args.base_branch
                )
            except ValueError as error:
                raise StateError(
                    str(error), "retain the feature's saved base branch"
                ) from None
        if args.unlinked or args.description or args.team or getattr(args, "area", ""):
            raise StateError(
                "--unlinked, --description, --team, and --area belong to a feature's "
                "first stage only",
                "run the same command without them",
            )
        return []
    require_own_orca_worktree(ws.root, ws.slug)
    applied: list[str] = []
    from adlc import coordination

    request = coordination.DriverState.load(
        ws.directory / coordination.STATE_FILE, ws.slug, str(ws.root)
    ).start
    try:
        selected = workspace.selected_branch_name(
            ws.root,
            (request or ws.state) if created else ws.state,
            explicit=getattr(args, "base_branch", ""),
            new=created and not request,
        )
        if not created and request:
            if workspace.selected_branch_name(ws.root, request) != selected or (request.get("base_commit") and ws.state.get("base_commit") and request["base_commit"] != ws.state["base_commit"]):
                raise ValueError("the saved start request conflicts with the feature record")
        if request.get("base_branch") and (created or not ws.state.get("base_commit")):
            if (
                not request.get("base_commit")
                or workspace._git(ws.root, "rev-parse", "HEAD")
                != request["base_commit"]
            ):
                raise ValueError(
                    "the new worktree does not match the saved initial base commit"
                )
            ws.state["base_commit"] = request["base_commit"]
        if created or request.get("base_branch"):
            ws.state["base_branch"] = selected
        if created and not request.get("base_branch") and (getattr(args, "base_branch", "") or adlc_config.load_config(ws.root).base_branch):
            coordination._fetch_selected_branch(ws.root, selected, say=applied.append)
    except ValueError as error:
        raise StateError(
            str(error), "retain the saved destination and resolve the startup conflict"
        ) from None
    if args.unlinked:
        if ws.state.get("task"):
            raise StateError(
                "--unlinked cannot discard a linked Linear issue",
                "keep the issue, or correct the record with `./adlc link`",
            )
        if not linear.declined(ws.state):
            applied += decide(
                ws,
                instant,
                question=linear.ISSUE_QUESTION,
                decision=linear.ISSUE_DECLINED,
                by="user",
                klass="product",
            )
    elif not ws.state.get("task") and not linear.declined(ws.state):
        applied += _link_or_create_issue(ws, args)
    try:
        applied += workspace.prepare_branch(
            ws.root,
            ws.slug,
            workspace_exists=not created or bool(request.get("base_commit")),
            base_recorded=bool(ws.state.get("base_commit")),
            recorded_branch=str(ws.state.get("branch") or ""),
            base_branch=selected,
        )
    except ValueError as error:
        # An issue created or linked is already in the record: a rerun after the
        # operator resolves the checkout resumes from here, not from a second
        # create. A record this begin created saves no base: the resolution,
        # such as a fast-forward, moves the head the rerun opens on.
        if ws.state.get("task"):
            if created:
                ws.state["base_commit"] = ""
            state.save(ws)
        raise StateError(
            str(error), "resolve the checkout and run the same command again"
        ) from None
    active_branch = workspace._git(
        ws.root, "symbolic-ref", "--quiet", "--short", "HEAD"
    )
    if active_branch:
        ws.state["branch"] = active_branch
    if (created and not request.get("base_commit")) or not ws.state.get("base_commit"):
        ws.state["base_commit"] = state.head(ws.root)
    return applied


def require_own_orca_worktree(root: Path, slug: str) -> None:
    """Refuse a feature's first begin outside the feature's own Orca worktree.

    The startup links the current worktree to the feature's Linear issue, so a
    first begin in the primary checkout or in another feature's worktree links
    the wrong worktree. Orca alone knows which checkouts it manages, so a
    listing it cannot give refuses too.
    """
    recovery = (
        f"run `./adlc orca start {slug} --title '<name>' --description "
        "'<the request>'` from the primary checkout; it creates the feature's own "
        "worktree and begins the specification there"
    )
    refusal = "a feature's first begin runs only in the feature's own Orca worktree"
    try:
        rows = linear.client().worktree_list()
    except (StateError, orca_cli.OrcaError) as error:
        raise StateError(
            f"{refusal}, and Orca cannot confirm this checkout: {error}", recovery
        ) from None
    here = root.resolve()
    listed = [row for row in rows if Path(row.path).resolve() == here]
    if len(listed) != 1:
        raise StateError(
            f"{refusal}, and Orca lists {len(listed)} worktrees at {here}", recovery
        )
    if listed[0].is_main:
        raise StateError(f"{refusal}; {here} is the primary checkout", recovery)
    listed_branch = listed[0].branch or ""
    if listed_branch != slug and not listed_branch.endswith(f"/{slug}"):
        raise StateError(
            f"{refusal}; {here} is the worktree of branch "
            f"{listed_branch or '(none)'}, not {slug}",
            recovery,
        )


def _link_or_create_issue(ws: Workspace, args: argparse.Namespace) -> list[str]:
    """Record the issue linked to this worktree, or create and link one.

    The worktree's Orca link names the feature's issue; only a worktree with
    none creates one, from the title and description the first begin takes.
    """
    orca = linear.client()
    issue = linear.linked(orca)
    if issue is not None:
        ws.state["task"] = issue.url
        return [
            f"recorded the worktree's Linear issue {issue.identifier}: {issue.url}",
            *_reported_linear(lambda: linear.name_feature(orca, ws)),
            *_reported_linear(lambda: linear.start_issue(orca, ws)),
        ]
    if not (args.title.strip() and args.description.strip()):
        raise StateError(
            "the worktree links no Linear issue, so the first begin creates one and "
            "needs --title and --description",
            "run the same command with the issue's title and description, link an "
            "existing issue with `orca worktree set --worktree current "
            "--linear-issue <key>`, or pass --unlinked when the operator chose to "
            "omit the issue",
        )
    linear.refuse_secret_shaped(args.title, "--title")
    linear.refuse_secret_shaped(args.description, "--description")
    from adlc import coordination

    issue, lines = linear.create(
        orca,
        slug=ws.slug,
        title=args.title,
        description=args.description,
        team=args.team,
        worktree=coordination.worktree_selector(ws.root, ws.slug),
        area=getattr(args, "area", ""),
        root=ws.root,
    )
    ws.state["task"] = issue.url
    return lines


def _reported_linear(write: Callable[[], list[str]]) -> list[str]:
    """One Linear write on the recorded issue; a failure is reported and never
    stops the stage, as a stage progress comment does."""
    try:
        return [f"Linear: {line}" for line in write()]
    except StateError as error:
        return [f"Linear: {error}; next: {error.next_action}"]


def _brief(
    root: Path,
    ws: Workspace,
    stage: str,
    args: argparse.Namespace,
    *,
    applied: list[str] | None = None,
    target: brief.Target | None = None,
) -> str:
    from adlc import brief
    resolved = (
        brief.resolve_target(ws, stage, args.target) if target is None else target
    )
    return brief.render(
        root,
        ws,
        stage,
        tool=args.tool,
        identity_source=getattr(args, "identity_source", ""),
        model=args.model,
        provider=args.provider,
        effort=args.effort,
        target=resolved,
        completion=completion_command(
            ws,
            stage,
            tool=args.tool,
            model=args.model,
            provider=args.provider,
            effort=args.effort,
            target=resolved,
        ),
        applied=applied,
    )


def _effective_next_stage(ws: Workspace) -> workflow_rules.NextStage:
    """The derived next stage, including post-close review obligations on a closed feature."""
    derived = workflow_rules.derive_next_stage(ws.state)
    if derived.stage in {"accept", "close", "code-security-review"} and not workflow_rules.open_reviews(ws.state) and any(
        "reviewed_tree" in e for e in ws.state.get("history", [])
    ):
        from adlc import merge

        missing = merge.uncovered_reviews(ws)
        if missing and (derived.stage != "code-security-review" or missing[0] == "code-review"):
            return workflow_rules.NextStage(
                stage=missing[0], text=f"{missing[0]} (changed product tree)",
                phases=workflow_rules.coverage(ws.state).implemented,
            )
    if not derived.stage and ws.state.get("status") == "closed":
        from adlc import merge

        post_close = merge.post_close_review_next(ws)
        if post_close.stage:
            return post_close
    return derived


def _derived_stage(ws: Workspace) -> str:
    """The stage `next` resolves to, or a refusal naming why it cannot."""
    derived = _effective_next_stage(ws)
    if derived.stage:
        return derived.stage
    raise StateError(
        f"the next stage derives to {derived.text!r}, which is not a stage to "
        "run; name the stage explicitly if that is wrong",
        "run `./adlc begin <stage-id> <slug> --tool <tool>` with the stage you mean",
    )


if __name__ == "__main__":  # pragma: no cover - exercised through `__main__.py`
    raise SystemExit(main())
