"""One persistent author owns a Lead feature's validated lifecycle writes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import select
import shlex
import shutil
import stat
import subprocess
import sys
from collections.abc import Iterator, Mapping
from contextvars import ContextVar
from dataclasses import asdict
from pathlib import Path
from typing import Any

from adlc import (
    SESSION_ID,
    affected,
    branch_commits,
    chooser,
    collector,
    config,
    critic_process,
    delivery_hold,
    documents,
    driver_state,
    events,
    execution,
    git_common_dir,
    install,
    lifecycle,
    operator_record,
    orca_cli,
    policy,
    quota,
    review_import,
    runtime_identity,
    stage_selection,
    startup,
    state,
    worker_observation,
    workflow_rules,
    workspace,
)

LOCAL_FILE = ".lead.json"
_claim: ContextVar[tuple[str, str] | None] = ContextVar("lead_claim", default=None)
_accepting: ContextVar[str] = ContextVar("lead_accepting", default="")


def no_lead() -> state.StateError:
    """The refusal of a Lead action on a feature that no Lead owns."""
    return state.StateError(
        "no Lead owns this feature",
        "start a feature with its Lead through `./adlc orca start`",
    )


def enabled(record: dict[str, Any]) -> bool:
    return record.get("execution_mode") == "lead"


def control_path(ws: state.Workspace) -> Path:
    """Keep writer proof outside the worktree that the child can edit."""
    checkout = hashlib.sha256(str(ws.root.resolve()).encode()).hexdigest()
    return (
        git_common_dir(ws.root, os.environ)
        / "adlc" / "lead" / checkout / f"{ws.slug}.json"
    )


def has_control(ws: state.Workspace) -> bool:
    """Ordinary record operations also work outside a Git checkout."""
    return (ws.root / ".git").exists() and control_path(ws).exists()


def control_files(ws: state.Workspace) -> dict[str, str | None]:
    return {
        path.name: path.read_bytes().decode("utf-8") if path.is_file() else None
        for path in (ws.path, ws.directory / "timeline.md")
    }


def control_state(ws: state.Workspace) -> dict[str, Any]:
    try:
        saved = json.loads(control_path(ws).read_text(encoding="utf-8"))
        if not isinstance(saved, dict) or not isinstance(saved.get("runtime"), dict):
            raise ValueError("not saved runtime evidence")
        return saved
    except (OSError, ValueError, subprocess.SubprocessError):
        raise state.StateError(
            "independent Lead runtime evidence is missing or unreadable",
            "retain the control files and reconcile the saved Lead; no writer release is proved",
        ) from None


def _discard_prompts(runtime: dict[str, Any]) -> None:
    # Older releases saved the launch text. No child result depends on it.
    for child in runtime.get("children", {}).values():
        child.pop("prompt", None)


def _worktree_copy(runtime: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in runtime.items() if key != "writer_children"}


def _writers(runtime: dict[str, Any]) -> list[dict[str, Any]]:
    writers = runtime.get("writer_children", [])
    if not isinstance(writers, list) or any(
        not isinstance(item, dict)
        or item.keys() != {"pid", "started"}
        or type(item["pid"]) is not int
        or item["pid"] <= 0
        or not isinstance(item["started"], str)
        or not item["started"]
        for item in writers
    ):
        raise ValueError("invalid writer identity")
    return writers


def _checked_control(ws: state.Workspace) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Check the worktree against independent evidence before any update."""
    saved = control_state(ws)
    runtime = saved["runtime"]
    try:
        mirror = json.loads((ws.directory / LOCAL_FILE).read_text(encoding="utf-8"))
        if not isinstance(mirror, dict):
            raise ValueError("invalid worktree runtime")
        if saved.get("files") is not None and saved["files"] != control_files(ws):
            raise ValueError("a lifecycle control file changed during child work")
        # An old checkpoint could stop after replacing only the worktree copy.
        # Either list can retain a reparented writer. Neither can clear the other.
        writers = _writers(runtime)
        for item in _writers(mirror):
            if item not in writers:
                writers.append(item)
        if writers:
            runtime["writer_children"] = writers
        expected = _worktree_copy(runtime)
        actual = _worktree_copy(mirror)
        if actual != expected:
            # The independent write may already have removed old prompts.
            _discard_prompts(actual)
            if actual != expected:
                raise ValueError("the runtime copy changed")
            mirror = None  # Finish removing the prompts on the next save.
        return saved, mirror
    except (OSError, ValueError, AttributeError, TypeError):
        raise state.StateError(
            "the Lead control files differ from their independent saved evidence",
            "retain the changed files for inspection and restore the saved control files before continuing",
        ) from None


def local(ws: state.Workspace) -> dict[str, Any]:
    if not (ws.directory / LOCAL_FILE).exists() and not has_control(ws):
        return {}
    saved, _ = _checked_control(ws)
    return saved["runtime"]


def save_local(ws: state.Workspace, value: dict[str, Any]) -> None:
    path = control_path(ws)
    if path.exists() or (ws.directory / LOCAL_FILE).exists():
        saved, mirror = _checked_control(ws)
    else:
        saved = {"files": None}
        mirror = None
    ws.directory.mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    _discard_prompts(value)
    # Only the independent file tracks the Lead's changing descendants.
    # A checkpoint that only updates these processes has one atomic replace.
    critic_process.save(path, {**saved, "runtime": value})
    stable = _worktree_copy(value)
    if mirror != stable:
        critic_process.save(ws.directory / LOCAL_FILE, stable)


def record_saved(ws: state.Workspace, files: dict[str, str | None]) -> None:
    """Retain the owner's rendered bytes, never a child's intervening disk edit."""
    if not enabled(ws.state):
        return
    saved = control_state(ws)
    saved["files"] = (
        files
        if any(
            child.get("status") == "pending"
            for child in ws.state["lead"]["children"]
        )
        else None
    )
    critic_process.save(control_path(ws), saved)


def caller(tool: str) -> tuple[str, int, str]:
    variable = {
        "codex": "CODEX_THREAD_ID",
        "claude-code": "CLAUDE_CODE_SESSION_ID",
        "antigravity": "ANTIGRAVITY_CONVERSATION_ID",
        "grok": runtime_identity.GROK_SESSION,
    }.get(tool, "")
    session = os.environ.get(variable, "")
    pid, started = worker_observation.manual_identity(tool)
    digest = collector.session_digest(tool, session)
    return digest, pid, started


def require_writer(ws: state.Workspace) -> None:
    runtime = local(ws)
    if not enabled(ws.state):
        return
    owner = ws.state["lead"]["owner"]
    digest, pid, started = caller(owner["tool"])
    if (
        not digest
        or not pid
        or digest != owner["session_digest"]
        or runtime.get("owner_id") != owner["id"]
        or pid != runtime.get("pid")
        # The same session shows another start text after the time zone changed
        # or across an upgrade from a legacy bare-local start string.
        or not worker_observation.same_or_zone_shift(
            runtime.get("pid_started") or "", started
        )
    ):
        raise state.StateError(
            "only the current Lead can write this feature's lifecycle record",
            f"resume the saved owner with `./adlc lead resume {ws.slug}`; "
            "children return their results to that owner",
            requirement="one-writer",
        )


def require_lead(ws: state.Workspace) -> None:
    """Refuse stage work on a record that the calling Lead does not own."""
    if not enabled(ws.state):
        raise no_lead()
    require_writer(ws)


def register_command(ws: state.Workspace) -> None:
    """Keep an exact CLI writer visible if its parent agent exits during work."""
    require_writer(ws)
    if not enabled(ws.state):
        return
    with driver_state.coordination_lock(ws.directory / driver_state.STATE_FILE):
        current = state.load(ws.root, ws.slug)
        require_writer(current)
        runtime = local(current)
        processes = worker_observation._processes()
        if processes is None:
            raise state.StateError(
                "the current command's writer process cannot be observed"
            )
        _remember_children(runtime, processes)
        save_local(current, runtime)


def _remember_children(
    runtime: dict[str, Any], processes: dict[int, tuple[int, str, str]]
) -> None:
    """Save the descendants of this Lead that run now, and drop those that exited.

    `require_writer` proved the caller, so the saved number is this Lead's own,
    also when a legacy start text differs by a time zone offset. A saved child
    stays unless its number is absent or belongs to another process
    (`start_matches`), because a child that still runs must hold the feature
    after the Lead exits."""
    kept = [
        item
        for item in runtime.get("writer_children", [])
        if (observed := processes.get(item["pid"])) is not None
        and worker_observation.start_matches(item["started"], observed[1]) is not False
    ]
    worker_observation.remember_children(
        runtime["pid"], runtime["pid_started"], kept, processes
    )
    runtime["writer_children"] = kept


def check_save(ws: state.Workspace) -> dict[str, Any] | None:
    """Check the writer and return the previous Lead state under the record lock."""
    require_writer(ws)
    current = state.load(ws.root, ws.slug).state if ws.path.is_file() else {}
    old = current.get("lead") or {}
    proposed = ws.state.get("lead") or {}
    if not enabled(current) and not enabled(ws.state):
        return
    if enabled(current) and (
        not enabled(ws.state) or old.get("selection") != proposed.get("selection")
    ):
        raise state.StateError("an active Lead feature retains its mode and selection")
    old_id = str((old.get("owner") or {}).get("id") or "")
    new_id = str((proposed.get("owner") or {}).get("id") or "")
    claiming = _claim.get() == (str(ws.path), old_id)
    if old_id != new_id or not enabled(current):
        if not claiming:
            raise state.StateError(
                "Lead ownership changes only through reconciled resume",
                f"run `./adlc lead resume {ws.slug}`",
            )
    sessions = proposed.get("sessions") or []
    if (
        any(c.get("status") == "pending" for c in old.get("children", []))
        and not _accepting.get()
    ):

        def protected(record: dict[str, Any]) -> tuple[Any, ...]:
            return (
                record.get("history"),
                record.get("phases"),
                [
                    run_identity_fields(row)
                    if row.get("kind") == "run"
                    else row
                    for row in record.get("execution") or []
                    if row.get("kind") in ("run", "phase")
                ],
            )

        if protected(current) != protected(ws.state):
            raise state.StateError(
                "collect and accept the existing child before lifecycle progression"
            )
    if sessions:
        session = sessions[-1]
        run = lifecycle.open_run(ws.state)
        entries = [
            row
            for row in ws.state.get("history") or []
            if row.get("seq")
            not in {r.get("seq") for r in current.get("history") or []}
        ]
        old_passes = {
            result.get("seq")
            for entry in current.get("history") or []
            for result in entry.get("resolution") or []
        }
        entries += [
            result
            for entry in ws.state.get("history") or []
            for result in entry.get("resolution") or []
            if result.get("seq") not in old_passes
        ]
        prior_run = lifecycle.open_run(current)
        if prior_run and run is None and entries:
            completed = entries[-1]["seq"]
            for contributor in sessions:
                if (
                    prior_run["seq"] in contributor["run_seqs"]
                    and completed not in contributor["run_seqs"]
                ):
                    contributor["run_seqs"].append(completed)
                unmeasured = contributor.get("unmeasured_wait_seqs")
                if (
                    isinstance(unmeasured, list)
                    and prior_run["seq"] in unmeasured
                    and completed not in unmeasured
                ):
                    unmeasured.append(completed)
            for child in proposed.get("children") or []:
                outcome = child.get("accepted") or child.get("failure") or {}
                if child["run_seq"] == prior_run["seq"] and outcome and not outcome.get("entry_seq"):
                    outcome["entry_seq"] = completed
        for row in ([run] if run else []) + entries:
            if row["seq"] not in session["run_seqs"]:
                session["run_seqs"].append(row["seq"])
            for phase in row.get("phases") or []:
                if phase not in session["phase_ids"]:
                    session["phase_ids"].append(phase)
    return current


def _card_comment(
    record: dict[str, Any],
    *,
    question: bool = False,
    delivery_hold_active: bool = False,
) -> str:
    from adlc import control

    run = lifecycle.open_run(record)
    stage = (run or record).get("stage")
    if not stage:
        return ""
    rows = record.get("execution") or []
    if question or control._open_row(rows, "human-wait"):
        return f"{stage} waiting for you"
    if control.active_operator_hold(record) or control._open_row(rows, "pause"):
        return f"{stage} held by you"
    if wait := control._open_row(rows, "system-wait"):
        return f"{stage} waiting for {wait['reason']}"
    if run:
        return f"{stage} running on {run['tool']}"
    if record.get("status") == "closed":
        return (
            "closed · delivery held"
            if delivery_hold_active
            else "closed · delivery pending"
        )
    return f"{stage} done" if record.get("history") else ""


def update_card(
    ws: state.Workspace,
    *,
    previous: dict[str, Any] | None = None,
    delivered: bool = False,
    orca: Any = None,
) -> None:
    """Publish only confirmed progress. A card failure cannot undo a saved transition."""

    if not enabled(ws.state) or not orca_cli.in_orca_terminal():
        return
    try:
        checkout = ws.root
        dropped = execution.is_dropped_scope(ws.state) and not lifecycle.open_run(ws.state)
        if delivered:
            from adlc import merge

            # Delivery recovery can run from a different checkout.
            branch = workspace.feature_branch(ws.root, ws.slug, ws.state).removeprefix("refs/heads/")
            target = merge._worktrees(ws.root).get(f"refs/heads/{branch}")
            if not target:
                return
            checkout = Path(target).resolve()
            comment = "delivered"
        elif dropped:
            comment = "dropped"
        else:
            owner = ws.state["lead"]["owner"]
            try:
                hold_active = delivery_hold.read(ws.root, ws.slug) is not None
            except state.StateError:
                hold_active = False
            if (
                previous is not None
                and previous.get("status") != "closed"
                and (previous.get("lead") or {}).get("owner") == owner
                and _card_comment(previous)
                == _card_comment(ws.state, delivery_hold_active=hold_active)
            ):
                return
            question = any(
                entry["harness"] == owner["tool"]
                and collector.session_digest(owner["tool"], entry["session"])
                == owner["session_digest"]
                for entry in operator_record.pending(ws.root, ws.slug)
            )
            comment = _card_comment(
                ws.state, question=question, delivery_hold_active=hold_active
            )
        if comment:
            client = orca or orca_cli.Orca(
                cwd=ws.root, timeout=operator_record.HOOK_ORCA_TIMEOUT_SECONDS
            )
            client.worktree_set(
                worktree=f"path:{checkout}",
                comment=comment,
                workspace_status="completed" if delivered or dropped else "in-progress",
            )
    except operator_record.HOOK_FAILURES as error:
        print(f"adlc: the worktree card was not updated: {error}", file=sys.stderr)


def fingerprint(ws: state.Workspace) -> str:
    """Hash product inputs, including untracked files, without local runtime files."""
    return file_digest(input_files(ws))


def pending(ws: state.Workspace) -> dict[str, Any]:
    from adlc import control

    run = lifecycle.open_run(ws.state)
    questions = [str(q["id"]) for q in ws.state.get("open_questions") or []]
    decisions = [
        str(row["seq"])
        for row in ws.state.get("execution") or []
        if row.get("kind") == "human-wait" and row.get("ended") is None
    ]
    derived = control._effective_next_stage(ws)
    owed = (
        "confirmation"
        if control.confirmation_unanswered(ws.state)
        else "approval"
        if control.approval_owed(ws.state)
        else "operator decision"
        if decisions
        else ""
    )
    action = (
        "answer " + ", ".join(questions)
        if questions
        else "answer " + owed
        if owed
        else f"continue run {run['seq']} ({run['stage']})"
        if run
        else derived.text
    )
    answer = {
        "head": state.head(ws.root),
        "input_fingerprint": fingerprint(ws),
        "pending_action": action,
        "next_command": (
            (
                f"./adlc critic launch {ws.slug}"
                if derived.stage in workflow_rules.CRITIC_STAGES
                else f"./adlc begin {derived.stage} {ws.slug} --tool {ws.state['lead']['owner']['tool']}"
                + (" --target " + ",".join(derived.phases) if derived.phases else "")
            )
            if not run and not questions and not owed and derived.stage
            else ""
        ),
        "run_seq": run["seq"] if run else None,
        "question_ids": questions,
        "wait_seqs": [int(seq) for seq in decisions],
        "child_requests": [
            child["request_id"]
            for child in ws.state["lead"]["children"]
            if child.get("status") == "pending"
        ],
    }
    active = next(
        (
            child
            for child in ws.state["lead"]["children"]
            if child["status"] == "pending"
        ),
        None,
    )
    if active and not questions and not owed:
        condition = child_state(ws, active)
        action = "collect" if condition in ("completed", "failed") else "wait"
        answer["pending_action"] = (
            f"{action} child {active['request_id']} ({condition})"
        )
        answer["next_command"] = (
            f"./adlc child {action} {ws.slug} {active['request_id']}"
        )
    elif run and run["stage"] in workflow_rules.CRITIC_STAGES and not questions and not owed:
        answer["pending_action"] = "launch the outstanding review"
        answer["next_command"] = f"./adlc critic launch {ws.slug}"
    elif (
        derived.stage == "specification"
        and answer["next_command"]
        and not ws.state.get("history")
        and not str(ws.state.get("title") or "").strip()
    ):
        answer["next_command"] += " --title '<feature name in your own words>'"
    elif (
        not run
        and not questions
        and not owed
        and not derived.stage
        and ws.state.get("status") == "closed"
        and execution.close_entry(ws.state) is not None
    ):
        hold = delivery_hold.read(ws.root, ws.slug)
        if hold is not None:
            answer["pending_action"] = delivery_hold.format_pending_action(hold)
            answer["next_command"] = ""
        else:
            answer["pending_action"] = "complete the existing delivery procedure"
            answer["next_command"] = f"./adlc merge {ws.slug}"
    return answer


def _closed_idle(ws: state.Workspace) -> bool:
    """True when a closed Lead feature has no open run or unaccepted child."""
    return (
        ws.state.get("status") == "closed"
        and lifecycle.open_run(ws.state) is None
        and not any(
            c.get("status") == "pending"
            for c in (ws.state.get("lead") or {}).get("children") or []
        )
    )


def checkpoint(
    ws: state.Workspace, *, write_closed: bool = False
) -> dict[str, Any]:
    require_writer(ws)
    persist = write_closed or not _closed_idle(ws)
    if persist and (ws.state.get("history") or lifecycle.open_run(ws.state)):
        collect_owner_usage(ws)
    snapshot = pending(ws)
    if persist:
        ws.state["lead"]["checkpoint"] = snapshot
    runtime = local(ws)
    processes = worker_observation._processes()
    if processes is not None:
        _remember_children(runtime, processes)
        save_local(ws, runtime)
    if persist:
        state.save(ws)
    elif (ws.root / ".adlc").is_dir():
        install.sync_open_run_state(ws.root, ws)
    return snapshot


def release_state(ws: state.Workspace) -> str:
    """Whether the saved Lead, its saved descendants, and its pending children exited.

    A saved process number that now shows another start time belongs to another
    process, so it is no writer. A lost runtime file, an unreadable process
    table, or a start time that differs only as between two time zones proves
    no exit."""
    try:
        runtime = local(ws)
    except state.StateError:
        return "unresolved"
    if (
        runtime.get("owner_id") != ws.state["lead"]["owner"]["id"]
        or not runtime.get("pid")
        or not runtime.get("pid_started")
    ):
        return "unresolved"
    processes = worker_observation._processes()
    if processes is None:
        return "unresolved"
    writers = [
        {"pid": runtime["pid"], "started": runtime["pid_started"]},
        *runtime.get("writer_children", []),
    ]
    evidence, _pid = worker_observation.writer_evidence(processes, writers)
    if evidence != "exited":
        return evidence
    if any(
        c.get("status") == "pending"
        and child_state(ws, c) in ("running", "unresolved")
        for c in ws.state["lead"]["children"]
    ):
        return "unresolved"
    return "exited"


def is_current_writer(ws: state.Workspace) -> bool:
    """Whether the caller is the current Lead writer of this Lead feature."""
    if not enabled(ws.state):
        return False
    try:
        require_writer(ws)
    except state.StateError:
        return False
    return True


def unsettled_children(ws: state.Workspace) -> list[str]:
    """The request id of each pending child that runs or whose exit is not proved."""
    return [
        str(c.get("request_id") or "")
        for c in ws.state["lead"]["children"]
        if c.get("status") == "pending"
        and child_state(ws, c) in ("running", "unresolved")
    ]


def delivery_self_hold(ws: state.Workspace) -> bool:
    """True when the current caller is the Lead owner itself delivering a closed
    feature with no open stage run and no active or unresolved ADLC children.

    Concurrent ADLC commands are already serialized by `runtime.activation(root)`;
    background application processes (such as a worktree dev server kept running
    for browser E2E checks) do not block the Lead's own delivery activation.
    """
    return (
        ws.state.get("status") == "closed"
        and lifecycle.open_run(ws.state) is None
        and is_current_writer(ws)
        and not unsettled_children(ws)
    )


def resume(root: Path, slug: str) -> dict[str, Any]:
    """Claim once after exact writer reconciliation, then return the next action."""
    path = workspace.workspace_dir(root, slug) / driver_state.STATE_FILE
    with driver_state.coordination_lock(path):
        saved = driver_state.DriverState.load(path, slug, str(root))
        ws = startup._feature_record(root, slug, saved.start)
        if not enabled(ws.state if ws.path.is_file() else saved.start):
            raise no_lead()
        if enabled(ws.state):
            try:
                require_writer(ws)
            except state.StateError:
                if release_state(ws) != "exited":
                    raise state.StateError(
                        "the previous Lead or child has not proved writer release",
                        "retain the existing writer and reconcile its exact process evidence",
                    ) from None
            else:
                from adlc import control

                control.reconcile_test_waits(ws, state.now())
                saved_checkpoint = checkpoint(ws)
                if lifecycle.open_run(ws.state) or ws.state.get("status") == "closed":
                    # Refresh card for interrupted runs and closed delivery-hold toggles.
                    update_card(ws)
                return {
                    "owner": ws.state["lead"]["owner"],
                    **saved_checkpoint,
                    "delivery_hold": delivery_hold.read(ws.root, ws.slug),
                }
        # A released owner identifies the harness to inspect. Only an unclaimed
        # launch still binds the caller to a particular model and effort.
        previous = local(ws)
        owner_now = (ws.state.get("lead") or {}).get("owner") or {}
        reservation = previous.get("reservation")
        selection = reservation or owner_now or saved.start["lead"]
        claiming_launch = not owner_now or bool(
            reservation or previous.get("launch_pending")
        )
        tool = selection["tool"]
        digest, pid, started = caller(tool)
        retry = f"retry `./adlc lead resume {slug}` in this session"
        if not digest:
            raise state.StateError(
                f"the {tool} session ID is missing or invalid",
                f"once {tool} exposes its session ID, {retry}",
            )
        if not pid or not started:
            raise state.StateError(
                f"cannot identify one native {tool} writer process and its start time",
                f"run directly from the native {tool} process and {retry}",
            )
        identity = runtime_identity.resolve(root, tool).identity
        observed, _, supplied = runtime_identity._measured(
            root, tool, os.environ, codex_root=None, home=None
        )
        if (
            not supplied
            or observed.model == policy.UNKNOWN
            or observed.model != identity.model
        ):
            raise state.StateError(
                f"no consistent model measurement for this {tool} session",
                f"once the session records its model, {retry}",
            )
        if identity.effort == policy.UNKNOWN or (
            not claiming_launch and observed.effort != identity.effort
        ):
            raise state.StateError(
                f"no consistent effort measurement for this {tool} session",
                f"once the session reports its effort, {retry}",
            )
        if claiming_launch and (
            identity.model != selection["model"]
            or (selection.get("effort") and identity.effort != selection["effort"])
        ):
            raise state.StateError(
                "the measured model or effort differs from the pending Lead launch",
                f"use the selected model and effort in the launch terminal and {retry}",
            )
        table = policy.load(root)
        if tool in policy.runners_of(ws.state).excluded:
            raise state.StateError(f"The Lead harness {tool} is excluded.")
        old_id = str(owner_now.get("id") or "")
        owner = {
            "id": orca_cli.new_request_id(),
            "tool": tool,
            **asdict(identity),
            "session_digest": digest,
        }
        if not table.harness(tool) or not table.harness(tool).supports(
            owner["model"], owner["effort"]
        ):
            raise state.StateError(
                "the measured Lead identity is outside the current policy"
            )
        if (
            old_id
            and previous.get("native_session")
            and (ws.state.get("history") or lifecycle.open_run(ws.state))
        ):
            collect_owner_usage(
                ws, owner=ws.state["lead"]["owner"], session=previous["native_session"]
            )
        # The saved terminal reserves a launch that no session claimed yet. After
        # a claim it only routes messages, and a session can move to another one.
        if (
            previous.get("launch_pending")
            and previous.get("terminal")
            and previous["terminal"] != orca_cli.in_orca_terminal()
        ):
            raise state.StateError("the caller is not the saved Lead launch terminal")
        open_now = lifecycle.open_run(ws.state)
        if old_id and owner_now.get("tool") == "antigravity":
            from adlc import control, operator_record, workflow_rules

            open_author_run = (
                open_now is not None
                and open_now.get("stage") not in workflow_rules.CRITIC_STAGES
            )
            pending_child = any(
                c.get("status") == "pending"
                for c in (ws.state.get("lead") or {}).get("children") or []
            )
            between_stage_wait = (
                open_now is None
                and not pending_child
                and ws.state.get("status") == "active"
                and (
                    control.confirmation_unanswered(ws.state)
                    or control.approval_owed(ws.state)
                )
            )
            owner_digest = str(owner_now.get("session_digest") or "")
            recoverable_decision_gap = (
                open_now is None
                and not pending_child
                and ws.state.get("status") == "active"
                and bool(owner_digest)
                and any(
                    isinstance(d, dict)
                    and isinstance(d.get("question_waits"), dict)
                    and d["question_waits"].get("status") == "unavailable"
                    and d["question_waits"].get("session_digest") == owner_digest
                    for d in ws.state.get("decisions") or []
                )
            )
            if open_author_run or between_stage_wait or recoverable_decision_gap:
                departing_env = {
                    k: v
                    for k, v in os.environ.items()
                    if k != "ANTIGRAVITY_CONVERSATION_ID"
                }
                if previous.get("native_session"):
                    departing_env["ANTIGRAVITY_CONVERSATION_ID"] = str(
                        previous["native_session"]
                    )
                already_unmeasured = bool(
                    open_author_run
                    and open_now is not None
                    and operator_record._has_prior_unmeasured_handover(
                        ws.state, open_now.get("seq")
                    )
                )
                _, ag_status = operator_record.sync_antigravity_waits(
                    ws,
                    reason=control.owed_decision(ws.state),
                    tool="antigravity",
                    stage=str((open_now or {}).get("stage") or ""),
                    environ=departing_env,
                )
                departing_sessions = (ws.state.get("lead") or {}).get("sessions") or []
                departing_row = (
                    departing_sessions[-1]
                    if departing_sessions and isinstance(departing_sessions[-1], dict)
                    else None
                )
                if ag_status == "unavailable" and departing_row is not None:
                    if (
                        open_author_run
                        and open_now is not None
                        and not already_unmeasured
                    ):
                        unmeasured = departing_row.setdefault(
                            "unmeasured_wait_seqs", []
                        )
                        if open_now["seq"] not in unmeasured:
                            unmeasured.append(open_now["seq"])
                    elif between_stage_wait:
                        history_rows = [
                            e
                            for e in ws.state.get("history") or []
                            if isinstance(e, dict)
                        ]
                        non_critic = [
                            seq
                            for seq, label, _ in execution.lifecycle_records(
                                history_rows
                            )
                            if label not in workflow_rules.CRITIC_STAGES
                        ]
                        if non_critic:
                            target_seq = non_critic[-1]
                            unmeasured = departing_row.setdefault(
                                "unmeasured_wait_seqs", []
                            )
                            if target_seq not in unmeasured:
                                unmeasured.append(target_seq)
        lead = ws.state.setdefault(
            "lead",
            {
                "selection": selection,
                "sessions": [],
                "children": [],
                "checkpoint": {},
            },
        )
        ws.state["execution_mode"] = "lead"
        lead["owner"] = owner
        lead["sessions"].append({**owner, "run_seqs": [], "phase_ids": []})
        save_local(
            ws,
            {
                "owner_id": owner["id"],
                "pid": pid,
                "pid_started": started,
                "terminal": orca_cli.in_orca_terminal(),
                "writer_children": [],
                "children": previous.get("children", {}),
                "native_session": collector.own_session(tool)
                or os.environ.get(
                    "ANTIGRAVITY_CONVERSATION_ID"
                    if tool == "antigravity"
                    else runtime_identity.GROK_SESSION,
                    "",
                ),
            },
        )
        token = _claim.set((str(ws.path), old_id))
        try:
            from adlc import control

            control.reconcile_test_waits(ws, state.now())
            checkpoint(ws, write_closed=True)
        except BaseException:
            save_local(ws, previous)
            raise
        finally:
            _claim.reset(token)
        return {
            "owner": owner,
            **lead["checkpoint"],
            "delivery_hold": delivery_hold.read(ws.root, ws.slug),
        }


def selection_for(root: Path, model: str | None, build: str) -> dict[str, str]:
    table = policy.load(root)
    harness, sep, name = (model or "").partition(":")
    if not sep:
        name, harness = harness, ""
    if model is not None and not name.strip():
        raise state.StateError("an explicit Lead selection requires a model")
    if not name:
        candidate = table.harness(build).candidate("build", "complex")
        name = candidate.model
        harness = build
    if not harness:
        candidates = [
            (len(family.family), tool)
            for tool in (*table.build_harness, *table.harnesses)
            if (family := table.harness(tool).family_of(policy.normalize_model(name)))
            and shutil.which(table.harness(tool).command)
        ]
        if candidates:
            longest = max(length for length, _ in candidates)
            harness = next(tool for length, tool in candidates if length == longest)
    choice = policy.resolve_model_selection(
        table,
        model=name,
        harness=harness or None,
        effort=None,
        stage_class="build",
        complexity="complex",
        tie_harnesses=table.build_harness,
    )
    if not shutil.which(table.harness(choice.tool).command):
        raise state.StateError("the selected Lead harness is not installed")
    return {"tool": choice.tool, "model": choice.model, "effort": choice.effort}


def validate_preferences(
    root: Path, *, profile: dict[str, dict[str, str]] | None = None
) -> dict[str, dict[str, str]]:
    """Validate policy compatibility without treating installation as syntax."""
    table = policy.load(root)
    if profile is None:
        profile = config.load_config(root).lead
    allowed = {
        "author": table.author_harnesses,
        "delegate": ("codex", "antigravity"),
        "critic": table.reviewers,
    }
    for role, preference in profile.items():
        tool = preference["tool"]
        if tool not in allowed[role] or table.harness(tool) is None:
            raise state.StateError(
                f"lead.{role}.tool is not an eligible policy harness"
            )
        candidates = (
            [
                table.specification_candidate(tool, need)
                for need in policy.SPECIFICATION_NEEDS
            ]
            if role == "author"
            else [
                table.candidate(tool, kind, complexity)
                for kind in (
                    ("build",)
                    if role == "delegate"
                    else ("review", "spec-review", "plan-review")
                )
                for complexity in policy.COMPLEXITY_ORDER
            ]
        )
        for candidate in candidates:
            if not stage_selection.preferred_candidate(
                table, tool, candidate, preference
            ):
                raise state.StateError(
                    f"lead.{role} has no applicable policy candidate"
                )
    return profile


def role_candidates(
    root: Path,
    record: dict[str, Any],
    role: str,
    reading: quota.Reading,
    *,
    need: str = "",
    exact: dict[str, str] | None = None,
    stage: str = "implement",
    delegate_class: str = "build",
) -> list[dict[str, str]]:
    """Build permitted identities before joint provider feasibility and ranking."""
    table = policy.load(root)
    runners = policy.runners_of(record)
    # A preferred model replaces the policy cell, so it would hide the light one.
    profile = (
        {}
        if role == "delegate" and delegate_class == "light"
        else config.load_config(root).lead.get(role, {})
    )
    tools = (
        (
            (runners.build,)
            if runners.build
            else tuple(
                dict.fromkeys(
                    (
                        *table.lead_order(need, table.build_harness),
                        *((profile["tool"],) if profile.get("tool") else ()),
                    )
                )
            )
        )
        if role != "critic"
        else (runners.review or table.lead_order("review", table.reviewers))
    )
    if role == "delegate":
        tools = tuple(tool for tool in tools if tool in ("codex", "antigravity"))
    kind = (
        "specification"
        if role == "author"
        else delegate_class
        if role == "delegate"
        else "review"
    )
    selected = (
        runners.stages.get("specification") or runners.specification
        if role == "author"
        else runners.stage_selection("code-review")
        if role == "critic"
        else runners.stages.get(stage)
    )
    if exact is None and selected:
        exact = {key: getattr(selected, key) for key in ("tool", "model", "effort")}
    elif (
        exact
        and selected
        and any(exact[key] != getattr(selected, key) for key in exact)
    ):
        return []
    if exact and role == "author" and not runners.build:
        tools = (exact["tool"],) if exact["tool"] in table.author_harnesses else ()
    candidates = []
    for tool in tools:
        candidate = (
            table.specification_candidate(tool, need)
            if role == "author"
            else table.candidate(tool, kind, policy.complexity_of(record))
        )
        candidate = stage_selection.routed(
            table,
            tool,
            stage_selection.preferred_candidate(table, tool, candidate, profile),
            reading,
        )
        if exact:
            if tool != exact["tool"]:
                continue
            candidate = policy.Candidate(exact["model"], exact["effort"])
        if (
            candidate
            and tool not in runners.excluded
            and stage_selection.is_installed(table, tool)
            and table.harness(tool).supports(candidate.model, candidate.effort)
            and not reading.at_cutoff(tool, candidate.model)
            and (role == "author" or table.harness(tool).headless)
        ):
            candidates.append(
                {"tool": tool, "model": candidate.model, "effort": candidate.effort}
            )
    return candidates


def ranked_candidates(
    root: Path, record: dict[str, Any], role: str,
    candidates: list[dict[str, str]], reading: quota.Reading,
) -> list[dict[str, str]]:
    """Compare quota only among identities that can perform this role."""
    profile = config.load_config(root).lead.get(role, {})
    ordered = reading.order(
        ((c["tool"], c["model"]) for c in candidates),
        preferred=profile.get("tool", ""),
        used=(
            startup.recent_builds(root, str(record.get("slug") or ""), policy.load(root))
            if role == "author" else None
        ),
    )
    return sorted(candidates, key=lambda c: ordered.index((c["tool"], c["model"])))


def select_pairing(
    root: Path,
    record: dict[str, Any],
    need: str,
    reading: quota.Reading,
    *,
    exact: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Rank delegates separately and prefer a critic from another provider."""
    table = policy.load(root)
    view = {
        **record,
        "complexity": {
            "bounded": "trivial",
            "ordinary": "standard",
            "substantial": "complex",
            "exceptional": "complex",
        }[need],
    }
    authors = role_candidates(root, view, "author", reading, need=need, exact=exact)
    critics = role_candidates(root, view, "critic", reading)
    delegates = role_candidates(root, view, "delegate", reading)
    def independent_critics(author: dict[str, str]) -> list[dict[str, str]]:
        provider = table.provider_of(author["tool"], author["model"])
        return [c for c in critics if provider != policy.UNKNOWN and
                table.provider_of(c["tool"], c["model"]) not in (provider, policy.UNKNOWN)]

    if not critics:
        raise state.StateError(stage_selection.selection_hold_reason(
            table, view, "code-review", reading=reading,
            review_preference=config.load_config(root).lead.get("critic"),
        ))
    preferred = [a for a in authors if independent_critics(a)]
    for author in ranked_candidates(root, view, "author", preferred or authors, reading):
        independent = independent_critics(author)
        ranked = ranked_candidates(root, view, "delegate", delegates, reading)
        delegate = ranked[0] if ranked else None
        if delegate:
            family = table.provider_of(delegate["tool"], delegate["model"])
            independent = [
                c for c in independent if table.provider_of(c["tool"], c["model"]) != family
            ] or independent
        critic = ranked_candidates(root, view, "critic", independent or critics, reading)[0]
        return {
            "author": author,
            "delegate": delegate,
            "critic": critic,
            "reason": "quota room per active assignment when every reading exists, else active work; then repository preference then policy order",
        }
    raise state.StateError(
        "no eligible Lead under the selected harness, exclusion, installation and quota cutoff restrictions",
        "retain the saved request; retry when eligible capacity is available or correct the explicit restrictions",
    )


def author_families(ws: state.Workspace, table: policy.Policy) -> set[str]:
    """Provider families that already authored this feature's spec, plan, or code."""
    families: set[str] = set()

    def add(tool: str, model: str, provider: str = "") -> None:
        resolved = (
            provider
            if provider and provider != policy.UNKNOWN
            else stage_selection.tool_provider(table, tool, model)
        )
        if resolved != policy.UNKNOWN:
            families.add(resolved)
            return
        possible = stage_selection._possible_providers(table, tool, model)
        if possible:
            families.update(possible)
        else:
            families.add(policy.UNKNOWN)

    for session in (ws.state.get("lead") or {}).get("sessions") or []:
        add(
            str(session.get("tool") or ""),
            str(session.get("model") or ""),
            str(session.get("provider") or ""),
        )
    for child in (ws.state.get("lead") or {}).get("children") or []:
        accepted = child.get("accepted") or child.get("failure") or {}
        if child.get("role") == "delegate" and accepted.get("contributed"):
            producer = accepted.get("producer") or {}
            add(
                str(producer.get("tool") or ""),
                str(producer.get("model") or ""),
                str(producer.get("provider") or ""),
            )
    for entry in ws.state.get("history") or []:
        stage = str(entry.get("stage") or "")
        if stage and stage not in workflow_rules.CRITIC_STAGES:
            add(
                str(entry.get("tool") or ""),
                str(entry.get("model") or ""),
                str(entry.get("provider") or ""),
            )
    return families


def select_replacement(
    root: Path,
    ws: state.Workspace,
    saved: Any,
    reading: quota.Reading,
    previous_critics: set[str],
    *,
    unavailable_tool: str = "",
    explicit_model: str | None = None,
    allow_override: bool = False,
) -> dict[str, str]:
    """Select an eligible replacement Lead when the active Lead model is unavailable
    or explicitly replaced by the operator.

    Prefer a new provider that leaves an independent reviewer available.
    """
    table = policy.load(root)
    existing_authors = author_families(ws, table)
    need = (saved.start.get("lead_assessment") or {}).get("need") or {
        "trivial": "bounded",
        "standard": "ordinary",
        "complex": "substantial",
    }.get(policy.complexity_of(ws.state), "ordinary")
    view = selection_view(ws.state, saved.start)
    if allow_override and unavailable_tool:
        runners_view = dict(view.get("runners") or {})
        if runners_view.get("build") == unavailable_tool:
            runners_view.pop("build", None)
        spec_sel = runners_view.get("specification")
        if isinstance(spec_sel, dict) and spec_sel.get("tool") == unavailable_tool:
            runners_view.pop("specification", None)
        stages_view = dict(runners_view.get("stages") or {})
        spec_stage = stages_view.get("specification")
        if isinstance(spec_stage, dict) and spec_stage.get("tool") == unavailable_tool:
            stages_view.pop("specification", None)
            runners_view["stages"] = stages_view
        view = {**view, "runners": runners_view}
    view = {
        **view,
        "complexity": {
            "bounded": "trivial",
            "ordinary": "standard",
            "substantial": "complex",
            "exceptional": "complex",
        }.get(need, "standard"),
    }
    critics = role_candidates(root, view, "critic", reading)
    if not critics:
        raise state.StateError(stage_selection.selection_hold_reason(
            table, view, "code-review", reading=reading,
            review_preference=config.load_config(root).lead.get("critic"),
        ))
    if explicit_model is not None:
        cleaned = explicit_model.strip()
        if not cleaned:
            raise state.StateError(
                "an explicit Lead replacement requires a harness or model"
            )
        if ":" not in cleaned and cleaned in table.harnesses:
            profile = config.load_config(root).lead.get("author", {})
            candidate = stage_selection.routed(
                table,
                cleaned,
                stage_selection.preferred_candidate(
                    table,
                    cleaned,
                    table.specification_candidate(cleaned, need),
                    profile,
                ),
                reading,
            )
            if (
                candidate is None
                or not stage_selection.is_installed(table, cleaned)
                or not table.harness(cleaned).supports(candidate.model, candidate.effort)
            ):
                raise state.StateError(
                    f"no eligible policy model is available for replacement Lead harness {cleaned!r}"
                )
            requested = {
                "tool": cleaned,
                "model": candidate.model,
                "effort": candidate.effort,
            }
        else:
            requested = selection_for(root, cleaned, "codex")
        if requested["tool"] not in table.author_harnesses:
            raise state.StateError(
                f"replacement Lead harness {requested['tool']!r} is not an eligible author harness"
            )
        runners = policy.runners_of(ws.state)
        if requested["tool"] in runners.excluded:
            raise state.StateError(
                f"replacement Lead harness {requested['tool']!r} is excluded on this feature"
            )
        if reading.at_cutoff(requested["tool"], requested["model"]):
            raise state.StateError(
                "the requested replacement Lead model is at its quota cutoff"
            )
        if not stage_selection.is_installed(table, requested["tool"]):
            raise state.StateError("The requested replacement Lead is unavailable on PATH.")
        return requested
    if not allow_override and saved.start.get("lead_explicit"):
        raise state.StateError(
            "the explicitly selected Lead model is unavailable",
            f"run `./adlc lead replace {ws.slug} [--lead <harness[:model]>]` to authorize a replacement Lead",
        )
    authors = role_candidates(root, view, "author", reading, need=need)
    if not authors:
        raise state.StateError("No installed replacement Lead meets the model, exclusion and quota cutoff restrictions.")
    def preference(author: dict[str, str]) -> tuple[bool, bool]:
        provider = table.provider_of(author["tool"], author["model"])
        families = existing_authors | {provider, policy.UNKNOWN}
        return (
            provider in previous_critics or provider == policy.UNKNOWN,
            not any(table.provider_of(c["tool"], c["model"]) not in families for c in critics),
        )
    return min(ranked_candidates(root, view, "author", authors, reading), key=preference)


def prepare_start(root: Path, slug: str, saved: Any, *, orca: Any) -> None:
    """Save one request judgment before the launch lock and preserve its cause."""
    validate_preferences(root)
    if saved.start.get("lead_assessment"):
        return
    evidence, available = startup.request_evidence(saved.start, orca)
    record = startup._feature_record(root, slug, saved.start).state
    answer = (
        chooser.assess_request(
            root, evidence, excluded=policy.runners_of(record).excluded
        )
        if available
        else chooser.Failure("linked request evidence is unavailable")
    )
    judged = (
        isinstance(answer, chooser.Proposal)
        and answer.value in policy.SPECIFICATION_NEEDS
    )
    assessment = {
        "need": answer.value if judged else policy.load(root).specification_fallback,
        "source": "assessment" if judged else "fallback",
        "reason": chooser.bounded_reason(answer.reason),
    }
    if isinstance(answer, chooser.Proposal):
        assessment.update(tool=answer.tool, model=answer.model, effort=answer.effort)
    else:
        assessment["reason"] = chooser.bounded_reason(
            "; ".join((answer.reason, *answer.candidate_outcomes))
        )
    saved.start["lead_assessment"] = assessment
    saved.save(workspace.workspace_dir(root, slug) / driver_state.STATE_FILE)


def selection_view(record: dict[str, Any], start: dict[str, Any]) -> dict[str, Any]:
    """Automatic startup choices are recommendations, not explicit restrictions."""
    view = {**record, "runners": dict(record.get("runners") or {})}
    if not startup.operator_build(record, start):
        view["runners"].pop("build", None)
    specification = view["runners"].get("specification") or {}
    if specification.get("source") in ("assessment", "fallback"):
        view["runners"].pop("specification", None)
    return view


def start_terminal(
    root: Path,
    slug: str,
    *,
    orca: Any,
    saved: Any,
    replace: bool = False,
    replace_model: str | None = None,
) -> dict[str, Any]:
    """Reuse startup preparation; persist creation intent before launching a Lead."""
    ws = startup._feature_record(root, slug, saved.start)
    runtime = local(ws)
    terminals = [
        t
        for t in orca.terminal_list()
        if t.worktree_path and Path(t.worktree_path).resolve() == root.resolve()
    ]
    if enabled(ws.state):
        condition = release_state(ws)
        if condition != "exited":
            if replace:
                raise state.StateError(
                    "the previous Lead or child has not proved writer release; no replacement was started",
                    "wait for any running critic/delegate child to finish and exit the current Lead terminal before retrying",
                )
            handle = runtime.get("terminal", "")
            if condition == "running" and any(t.handle == handle for t in terminals):
                return {
                    "action": "found",
                    "terminal": handle,
                    "selection": {
                        key: ws.state["lead"]["owner"][key]
                        for key in ("tool", "model", "effort")
                    },
                }
            raise state.StateError(
                "saved Lead ownership is unresolved; no replacement was started"
            )
    elif replace:
        raise state.StateError(
            "lead replace applies only to an existing Lead feature",
            f"start the feature first with `./adlc orca start {slug}`",
        )
    if runtime.get("launch_pending"):
        matches = [
            t
            for t in terminals
            if t.title == runtime["title"]
            and t.handle not in runtime["terminals_before"]
        ]
        if len(matches) == 1:
            runtime["terminal"] = matches[0].handle
            save_local(ws, runtime)
            return {"action": "found", "terminal": matches[0].handle}
        raise state.StateError(
            "the prior Lead launch is unresolved; no second terminal was started"
        )
    table = policy.load(root)
    owner_selection = (
        {key: ws.state["lead"]["owner"][key] for key in ("tool", "model", "effort")}
        if enabled(ws.state) and (ws.state.get("lead") or {}).get("owner")
        else {}
    )
    selection = (
        owner_selection
        or (ws.state.get("lead") or {}).get("selection")
        or saved.start.get("lead", {})
    )
    reading = quota.with_active(root, quota.read())
    previous_critics = reviewed_families(ws)
    runners = policy.runners_of(ws.state)
    harness = table.harness(selection["tool"]) if selection else None
    unavailable = bool(selection) and (
        reading.at_cutoff(selection["tool"], selection["model"])
        or selection["tool"] in runners.excluded
        or harness is None
        or not harness.supports(selection["model"], selection["effort"])
    )
    replaced = False
    if not enabled(ws.state) and saved.start.get("lead_assessment"):
        assessed = saved.start["lead_assessment"]
        pairing = select_pairing(
            root,
            selection_view(ws.state, saved.start),
            assessed["need"],
            reading,
            exact=saved.start.get("lead") if saved.start.get("lead_explicit") else None,
        )
        selection = pairing["author"]
        saved.start.update(lead=selection, lead_pairing=pairing)
        if saved.start.get("build_source") != "explicit --build":
            saved.start["build"] = selection["tool"]
            saved.start["build_source"] = "initial Lead pairing"
        if not policy.runners_of(
            selection_view(ws.state, saved.start)
        ).specification and not (saved.start.get("stages") or {}).get("specification"):
            saved.start["specification"] = {
                **selection,
                "need": assessed["need"],
                "source": assessed["source"],
            }
        saved.save(ws.directory / driver_state.STATE_FILE)
        unavailable = False
    elif enabled(ws.state) and (replace or unavailable):
        selection = select_replacement(
            root,
            ws,
            saved,
            reading,
            previous_critics,
            unavailable_tool=selection["tool"] if selection else "",
            explicit_model=replace_model,
            allow_override=replace,
        )
        unavailable = False
        replaced = True
    if (
        unavailable
        or reading.at_cutoff(selection["tool"], selection["model"])
    ):
        raise state.StateError("the saved Lead model is at its quota cutoff")
    title = f"Lead | {slug} | {orca_cli.new_request_id()}"
    runtime.update(
        launch_pending=True,
        title=title,
        terminals_before=[t.handle for t in terminals],
        reservation=selection,
    )
    save_local(ws, runtime)
    chosen = stage_selection.Selection(
        stage="specification",
        stage_class="specification",
        reason="replacement Lead choice" if replaced else "saved Lead choice",
        **selection,
    )
    table = policy.load(root)
    argv = table.launch_argv(chosen.tool, chosen.model, chosen.effort)
    if chosen.tool == "codex":
        argv = codex_hook_argv(root, argv)
    elif chosen.tool == "antigravity":
        argv = antigravity_trust_argv(root, argv)
    prompt = (
        f"Use the adlc skill as the Lead Author of {slug}. First run "
        f"`./adlc lead resume {slug}`. Follow its derived action in this session "
        "through the selected lifecycle, with existing questions, approvals, and "
        "merge authority. Only you invoke lifecycle writes. Checkpoint before "
        "operator waits. Resume an open run; never abandon it on recovery. "
        "Do not dispatch a stage author."
    )
    prompt_args = (
        ("--prompt-interactive", prompt) if chosen.tool == "antigravity" else (prompt,)
    )
    terminal = orca.terminal_create(
        launch_text(table, chosen, root=root, argv=(*argv, *prompt_args)),
        title,
        worktree=f"path:{root.resolve()}",
    )
    runtime["terminal"] = terminal.handle
    save_local(ws, runtime)
    saved_pairing = saved.start.get("lead_pairing") or {}
    quota_roles = (
        saved_pairing
        if not replaced and saved_pairing.get("author") == selection
        else {"author": selection}
    )
    return {
        "action": "opened",
        "terminal": terminal.handle,
        "selection": selection,
        "active_load": reading.load(selection["tool"], selection["model"]),
        "quota": {
            role: reading.facts(choice["tool"], choice["model"])
            for role, choice in quota_roles.items()
            if role in ("author", "delegate", "critic") and choice
        },
    }


def replace_terminal(
    root: Path, slug: str, *, orca: Any, model: str | None = None
) -> dict[str, Any]:
    """Explicitly launch an eligible replacement Lead after writer release."""
    path = workspace.workspace_dir(root, slug) / driver_state.STATE_FILE
    with driver_state.allocation_lock(root), driver_state.coordination_lock(path):
        saved = driver_state.DriverState.load(path, slug, str(root))
        return start_terminal(
            root, slug, orca=orca, saved=saved, replace=True, replace_model=model
        )


def status(root: Path, slug: str) -> dict[str, Any]:
    ws = state.load(root, slug)
    if not enabled(ws.state):
        raise no_lead()
    return {
        "execution_mode": "lead",
        **ws.state["lead"],
        "next": pending(ws),
        "delivery_hold": delivery_hold.read(ws.root, ws.slug),
    }


def publish_notes(root: Path, slug: str, *, orca: Any = None) -> dict[str, Any]:
    """Publish pending post-close observations for a Lead feature to Linear."""
    from adlc import linear

    ws = state.load(root, slug)
    if not enabled(ws.state):
        raise no_lead()
    return linear.publish_notes(linear.client() if orca is None else orca, ws)


def completion_trailers(ws: state.Workspace) -> tuple[str, ...]:
    require_writer(ws)
    entry = (ws.state.get("history") or [{}])[-1]
    owner = ws.state["lead"]["owner"]
    return (
        f"ADLC-Lead: {owner['id']} {owner['session_digest']} entry {entry.get('seq', 0)}",
    )


def record_problems(record: dict[str, Any]) -> list[str]:
    """The optional schema-4 contract contains references and sanitized identities."""
    if record.get("execution_mode") != "lead":
        return ["execution_mode must be lead when Lead metadata is present"]
    value = record.get("lead")
    if not isinstance(value, dict) or set(value) != {
        "selection",
        "owner",
        "checkpoint",
        "sessions",
        "children",
    }:
        return [
            "lead must contain selection, owner, checkpoint, sessions, and children"
        ]
    found = []
    identity_keys = {"id", "tool", "model", "provider", "effort", "session_digest"}

    def identity(row: Any, keys: set[str], where: str) -> None:
        if not isinstance(row, dict) or set(row) != keys:
            found.append(f"{where} has invalid identity fields")
            return
        for key in keys - {"run_seqs", "phase_ids", "unmeasured_wait_seqs"}:
            text = row[key]
            pattern = (
                execution.SESSION_DIGEST.pattern
                if key == "session_digest"
                else r"[A-Za-z0-9][A-Za-z0-9_.:-]*"
            )
            if not isinstance(text, str) or not re.fullmatch(pattern, text):
                found.append(f"{where}.{key} must be an identity token")

    identity(value["selection"], {"tool", "model", "effort"}, "lead.selection")
    identity(value["owner"], identity_keys, "lead.owner")
    sessions = value["sessions"]
    if not isinstance(sessions, list) or not sessions:
        found.append("lead.sessions must retain the owning sessions")
    else:
        for row in sessions:
            extra_keys = (
                {"unmeasured_wait_seqs"}
                if isinstance(row, dict) and "unmeasured_wait_seqs" in row
                else set()
            )
            identity(
                row,
                identity_keys | {"run_seqs", "phase_ids"} | extra_keys,
                "lead.sessions",
            )
            if isinstance(row, dict):
                for key, check in (
                    ("run_seqs", lambda n: type(n) is int and n > 0),
                    (
                        "phase_ids",
                        lambda p: (
                            isinstance(p, str)
                            and bool(re.fullmatch(r"[A-Za-z0-9-]+", p))
                        ),
                    ),
                ):
                    if not isinstance(row.get(key), list) or not all(
                        check(n) for n in row[key]
                    ):
                        found.append(f"lead.sessions.{key} must contain references")
                if "unmeasured_wait_seqs" in row:
                    if row.get("tool") != "antigravity":
                        found.append(
                            "lead.sessions.unmeasured_wait_seqs is only valid for antigravity sessions"
                        )
                    seqs = row.get("unmeasured_wait_seqs")
                    if (
                        not isinstance(seqs, list)
                        or not seqs
                        or not all(type(n) is int and n > 0 for n in seqs)
                    ):
                        found.append(
                            "lead.sessions.unmeasured_wait_seqs must contain references"
                        )
        if (
            isinstance(sessions[-1], dict)
            and isinstance(value["owner"], dict)
            and sessions[-1].get("id") != value["owner"].get("id")
        ):
            found.append("lead.owner must identify the latest session")
    checkpoint = value["checkpoint"]
    expected = {
        "head",
        "input_fingerprint",
        "pending_action",
        "next_command",
        "run_seq",
        "question_ids",
        "wait_seqs",
        "child_requests",
    }
    if not isinstance(checkpoint, dict) or set(checkpoint) != expected:
        found.append("lead.checkpoint must contain revision and pending references")
    else:
        for key, pattern in (
            ("head", r"[0-9a-f]{40,64}"),
            ("input_fingerprint", r"[0-9a-f]{64}"),
        ):
            if not isinstance(checkpoint[key], str) or not re.fullmatch(
                pattern, checkpoint[key]
            ):
                found.append(f"lead.checkpoint.{key} must be a Git or content digest")
        action = checkpoint["pending_action"]
        if not isinstance(action, str) or not action or "\n" in action:
            found.append("lead.checkpoint.pending_action must be one line")
        for key, pattern in (
            ("question_ids", r"Q[1-9][0-9]*"),
            ("child_requests", r"[A-Za-z0-9-]+"),
        ):
            if not isinstance(checkpoint[key], list) or not all(
                isinstance(n, str) and re.fullmatch(pattern, n) for n in checkpoint[key]
            ):
                found.append(f"lead.checkpoint.{key} must contain references")
        if not isinstance(checkpoint["wait_seqs"], list) or not all(
            type(n) is int and n > 0 for n in checkpoint["wait_seqs"]
        ):
            found.append("lead.checkpoint.wait_seqs must contain wait references")
        if checkpoint["run_seq"] is not None and (
            type(checkpoint["run_seq"]) is not int or checkpoint["run_seq"] < 1
        ):
            found.append("lead.checkpoint.run_seq must reference a run")
    if not isinstance(value["children"], list):
        found.append("lead.children must contain request records")
    else:
        seen = set()
        for child in value["children"]:
            found.extend(child_problems(child))
            if isinstance(child, dict):
                identifier = child.get("request_id")
                if isinstance(identifier, str):
                    if identifier in seen:
                        found.append("lead.children contains a duplicate request")
                    seen.add(identifier)
    return found


def child_problems(child: Any) -> list[str]:
    keys = {
        "request_id",
        "role",
        "stage",
        "phases",
        "run_seq",
        "input_sha",
        "input_fingerprint",
        "files",
        "selection",
        "result",
        "report",
        "status",
        "started",
        "accepted",
        "verification_runs",
    }
    if not isinstance(child, dict) or set(child) - {"failure"} != keys:
        return ["Lead child request has invalid fields"]
    found = []
    for key in ("request_id", "input_sha", "input_fingerprint"):
        if not isinstance(child[key], str) or not re.fullmatch(
            r"[a-zA-Z0-9-]+", child[key]
        ):
            found.append(f"Lead child {key} must be a revision or request token")
    if child["role"] not in ("delegate", "critic") or child["status"] not in (
        "pending",
        "accepted",
        "failed",
    ):
        found.append("Lead child role or status is invalid")
    failed = child["status"] == "failed"
    if failed != isinstance(child.get("failure"), dict) or (child["status"] == "accepted") != (child["accepted"] is not None):
        found.append("Lead child outcome disagrees with its status")
    if failed and isinstance(child.get("failure"), dict):
        drafts = child["failure"].get("drafts", [])
        if not isinstance(drafts, list) or any(
            not isinstance(row, dict) or row.get("origin_request_id") != child["request_id"]
            or not row.get("source_id") or not row.get("excerpt") for row in drafts
        ):
            found.append("Lead child draft objections need their source request")
    for key in ("files", "result", "report"):
        paths = child[key] if key == "files" else [child[key]]
        if not isinstance(paths, list) or any(
            not isinstance(p, str)
            or (p and (Path(p).is_absolute() or ".." in Path(p).parts))
            for p in paths
        ):
            found.append(f"Lead child {key} must name repository-relative paths")
    if not isinstance(child["selection"], dict) or set(child["selection"]) - {"requested_model"} != {
        "tool",
        "model",
        "effort",
    }:
        found.append("Lead child selection must name tool, model, and effort")
    if type(child["run_seq"]) is not int or child["run_seq"] < 1:
        found.append("Lead child must reference its author or critic run")
    if child["accepted"] is not None and (
        not isinstance(child["accepted"], dict)
        or set(child["accepted"])
        != {
            "result_digest",
            "producer",
            "usage_ref",
            "entry_seq",
            "contributed",
            "removed_input_fingerprint",
        }
    ):
        found.append(
            "Lead child acceptance must bind result, producer, usage, and entry"
        )
    return found


def child_for(ws: state.Workspace, request: str) -> dict[str, Any]:
    if not enabled(ws.state):
        raise state.StateError("child commands belong to a Lead feature")
    for child in ws.state["lead"]["children"]:
        if child["request_id"] == request:
            return child
    raise state.StateError("the child request is not recorded on this feature")


def child_state(ws: state.Workspace, child: dict[str, Any]) -> str:
    """An exit file and exact process observation are both required."""
    runtime = local(ws).get("children", {}).get(child["request_id"], {})
    if not runtime.get("log"):
        return "unresolved"
    log = ws.root / runtime["log"]
    process = critic_process.identity(
        log.with_suffix(".process.json"), runtime["owner_id"], child["request_id"]
    )
    processes = worker_observation._processes()
    if not process or processes is None:
        return "unresolved"
    observed = processes.get(process["pid"])
    if observed:
        same = worker_observation.start_matches(process["pid_started"], observed[1])
        if same is not False:
            return "running" if same else "unresolved"
    else:
        # A process group can outlive its leader. The system reassigns the
        # leader's number only after the group ended, so a reassigned number
        # needs no group test.
        group = critic_process.group_runs(process["pid"])
        if group is not False:
            return "running" if group else "unresolved"
    runner = processes.get(process["runner_pid"])
    if (
        runner
        and process["runner_pid"] != os.getpid()
        and not (ws.root / child["result"]).is_file()
    ):
        same = worker_observation.start_matches(process["runner_started"], runner[1])
        if same is not False:
            return "running" if same else "unresolved"
    evidence, _pid = worker_observation.writer_evidence(
        processes, runtime.get("writer_children", [])
    )
    if evidence != "exited":
        return evidence
    try:
        code = int(log.with_suffix(".exit").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unresolved"
    return "completed" if code == 0 else "failed"


def input_files(ws: state.Workspace, *, result: str = "") -> dict[str, str]:
    listed = branch_commits._git(
        ws.root, "ls-files", "--cached", "--others", "--exclude-standard", "-z"
    )
    if listed.returncode:
        raise state.StateError("the child input files cannot be read")
    omitted = {str(ws.path.relative_to(ws.root)), f"{ws.prefix}/timeline.md", result}
    found = {}
    for name in sorted(set(listed.stdout.split("\0")) - {""} - omitted):
        path = ws.root / name
        value = (
            os.readlink(path).encode()
            if path.is_symlink()
            else path.read_bytes()
            if path.is_file()
            else b"<deleted>"
        )
        mode = path.lstat().st_mode if path.exists() or path.is_symlink() else 0
        kind = (stat.S_IFMT(mode), bool(mode & 0o111))
        found[name] = hashlib.sha256(str(kind).encode() + b"\0" + value).hexdigest()
    return found


def file_digest(value: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def active_assignments(root: Path) -> list[tuple[str, str]]:
    """Use existing local records as reservations; keep uncertain starts active."""
    found = []
    listed = branch_commits._git(root, "worktree", "list", "--porcelain")
    roots = [
        Path(line.removeprefix("worktree "))
        for line in listed.stdout.splitlines()
        if line.startswith("worktree ")
    ]
    for checkout in roots or [root]:
        try:
            parent = checkout / workspace.features_dir(checkout)
            if not parent.is_dir():
                continue
            directories = list(parent.iterdir())
        except (state.StateError, OSError):
            if checkout.resolve() == root.resolve():
                raise
            continue
        for directory in directories:
            try:
                if directory.name != "archive" and directory.is_dir():
                    found.extend(_feature_assignments(checkout, directory))
            except (
                state.StateError,
                OSError,
                subprocess.CalledProcessError,
                orca_cli.BrowserError,
            ):
                # Keep reservations already counted. Writers check their own evidence.
                continue
    return found


def _feature_assignments(checkout: Path, directory: Path) -> Iterator[tuple[str, str]]:
    driver = driver_state.DriverState.load(
        directory / driver_state.STATE_FILE, directory.name, str(checkout)
    )
    pending_ws = state.Workspace(
        checkout, directory.name, directory / workspace.STATE_FILE, {}
    )
    if (
        not (directory / LOCAL_FILE).is_file()
        and not control_path(pending_ws).is_file()
    ):
        return
    if not (directory / workspace.STATE_FILE).is_file():
        runtime = local(pending_ws)
        choice = runtime.get("reservation") or driver.start.get("lead")
        if choice:
            yield choice["tool"], choice["model"]
        return
    ws = state.load(checkout, directory.name)
    local(ws)
    if not enabled(ws.state):
        return
    if release_state(ws) != "exited":
        owner = ws.state["lead"]["owner"]
        yield owner["tool"], owner["model"]
    for child in ws.state["lead"]["children"]:
        if child["status"] == "pending" and child_state(ws, child) in (
            "running",
            "unresolved",
        ):
            yield child["selection"]["tool"], child["selection"]["model"]


def ensure_children_reconciled(ws: state.Workspace) -> None:
    if any(c["status"] == "pending" for c in ws.state["lead"]["children"]):
        raise state.StateError(
            "the prior child must be collected and accepted before new work", requirement="one-writer"
        )


def delegate_choices(
    root: Path,
    ws: state.Workspace,
    start: dict[str, Any],
    reading: quota.Reading,
    classes: tuple[str, ...] = ("light", "build"),
) -> list[stage_selection.Selection]:
    """List the distinct coding assistants available for this run."""
    run = lifecycle.open_run(ws.state)
    view = selection_view(ws.state, start)
    choices: dict[tuple[str, str, str], stage_selection.Selection] = {}
    for stage_class in classes:
        for c in role_candidates(
            root, view, "delegate", reading, stage=run["stage"], delegate_class=stage_class
        ):
            identity = (c["tool"], c["model"], c["effort"])
            if identity not in choices:
                choices[identity] = stage_selection.Selection(
                    stage=run["stage"], stage_class=stage_class, **c
                )
    return list(choices.values())


def _unavailable_reason(
    root: Path,
    record: dict[str, Any],
    reading: quota.Reading,
    choice: tuple[str, str, str],
) -> str:
    tool, model, _ = choice
    if tool in policy.runners_of(record).excluded:
        return f"{tool} is excluded in this feature"
    table = policy.load(root)
    if table.harness(tool) and not stage_selection.is_installed(table, tool):
        return f"{tool} is not installed"
    return reading.at_cutoff(tool, model) or "it is not one of the current choices"


def _assistant_lines(slug: str, choices: list[stage_selection.Selection]) -> list[str]:
    if not choices:
        return ["No coding assistant can start now; continue the work yourself."]
    first = choices[0]
    return [
        "Coding assistants you can use now (optional). One at a time edits files in this "
        "worktree while you wait; you check the result and stay responsible for it.",
        *(
            f"- {c.tool} {c.model}, effort {c.effort} ({c.stage_class})"
            for c in sorted(choices, key=lambda c: c.tool != first.tool)
        ),
        f"Start one: ./adlc delegate {slug} --tool {first.tool} --model {first.model} "
        f"--effort {first.effort} --prompt '<task>' [--files <path> ...]",
        "Without --tool, --model and --effort, ADLC picks one.",
    ]


def coding_assistants(root: Path, ws: state.Workspace) -> list[str]:
    """The Lead's current delegate choices as text; empty when no delegate applies.

    The list is optional information, so an error in it stops no brief or resume.
    """
    run = lifecycle.open_run(ws.state)
    if not enabled(ws.state) or not run or run["stage"] not in ("implement", "resolve"):
        return []
    if any(c["status"] == "pending" for c in ws.state["lead"]["children"]):
        return ["No coding assistant can start until the earlier child is collected and accepted."]
    try:
        path = workspace.workspace_dir(root, ws.slug) / driver_state.STATE_FILE
        start = driver_state.DriverState.load(path, ws.slug, str(root)).start
        reading = quota.with_active(root, quota.read())
        return _assistant_lines(ws.slug, delegate_choices(root, ws, start, reading))
    except (state.StateError, OSError) as error:
        return [f"The coding assistants could not be read: {error}"]


def launch_child(
    root: Path,
    slug: str,
    *,
    role: str,
    prompt: str = "",
    files: tuple[str, ...] = (),
    choice: tuple[str, str, str] | None = None,
) -> dict[str, Any]:
    from adlc import brief, control, linear, verify

    linear.refuse_secret_shaped(prompt, "--prompt")
    path = workspace.workspace_dir(root, slug) / driver_state.STATE_FILE
    # A critic needs Lead-owned verification in its own run before dispatch.
    with driver_state.allocation_lock(root), driver_state.coordination_lock(path):
        ws = state.load(root, slug)
        require_writer(ws)
        ensure_children_reconciled(ws)
        run = lifecycle.open_run(ws.state)
        if role == "critic":
            table = policy.load(root)
            profile = validate_preferences(root)
            reading = quota.with_active(root, quota.read())
            stage = (
                run["stage"]
                if run
                else control._effective_next_stage(ws).stage
            )
            if stage not in workflow_rules.CRITIC_STAGES:
                raise state.StateError("no critic is due for this feature")
            target = brief.resolve_target(ws, stage, "")
            extra_producers = driver_state.delivery_repair_producers(
                ws, table, stage=stage
            )
            chosen = stage_selection.select_stage(
                table,
                ws.state,
                stage,
                phases=target.phases,
                target=target.text,
                extra_producers=extra_producers,
                reading=reading,
                review_preference=profile.get("critic"),
            )
            if (
                chosen is None
                or reading.at_cutoff(chosen.tool, chosen.model)
            ):
                raise state.StateError(
                    stage_selection.selection_hold_reason(table, ws.state, stage, reading=reading, review_preference=profile.get("critic"))
                )
            if not run:
                control.start(
                    ws,
                    stage,
                    chosen.tool,
                    state.now(),
                    target.phases,
                    identity=runtime_identity.RuntimeIdentity(
                        "unknown", "unknown", "unknown"
                    ),
                )
                state.save(ws)
        elif not run or run["stage"] not in ("implement", "resolve"):
            raise state.StateError(
                "delegated coding needs an open author implementation or resolve run"
            )
    verification_runs = []
    diagnostics = {}
    if role == "critic":
        checked = verify.run_with_wait(ws)
        if not checked.passed:
            raise state.StateError("Lead verification failed; no critic was launched")
        verification_runs.append(checked.seq)
        if stage in verify.FEATURE_TEST_STAGES:
            checked_cases = verify.run_debug_cases(
                state.load(root, slug), [], feature=True
            )
            if checked_cases is not None:
                if stop := verify.prerequisite_stop(checked_cases):
                    # Only the Lead can start the missing service: a critic
                    # could only report that the test evidence is missing.
                    raise state.StateError(
                        f"{stop.name} failed and stopped the feature verification before "
                        f"its first test; no critic was launched. Its command: {stop.command}",
                        " ".join([*stop.tail, "Make this command pass, then run "
                                  f"`./adlc critic launch {slug}` again"]),
                    )
                verification_runs.append(checked_cases.seq)
                if details := verify.pytest_execution_diagnostics(checked_cases.suites):
                    diagnostics = {
                        "verification_run": checked_cases.seq,
                        "coverage_gaps": details,
                        "next_action": verify.delivery_next_action(
                            slug, checked_cases.suites, checked_cases.feature_reader_modules,
                            report=checked_cases,
                        ),
                    }
    with driver_state.allocation_lock(root), driver_state.coordination_lock(path):
        ws = state.load(root, slug)
        require_writer(ws)
        ensure_children_reconciled(ws)
        table = policy.load(root)
        reading = quota.with_active(root, quota.read())
        run = lifecycle.open_run(ws.state)
        profile = validate_preferences(root)
        if not run:
            raise state.StateError("the author or critic run changed before launch")
        phases = tuple(run.get("phases") or ())
        stage = run["stage"]
        if role == "delegate":
            saved = driver_state.DriverState.load(path, slug, str(root))
            choices = delegate_choices(
                root, ws, saved.start, reading, ("light", "build") if choice else ("build",)
            )
            if choice:
                chosen = next((c for c in choices if (c.tool, c.model, c.effort) == choice), None)
                if chosen is None:
                    return {
                        "action": "choose-again",
                        "reason": f"{choice[0]} {choice[1]}, effort {choice[2]} cannot start now: "
                        + _unavailable_reason(root, ws.state, reading, choice),
                        "coding_assistants": _assistant_lines(slug, choices),
                    }
            elif choices:
                preferred = profile.get("delegate", {}).get("tool", "")
                first = reading.order(((c.tool, c.model) for c in choices), preferred=preferred)[0]
                chosen = next(c for c in choices if (c.tool, c.model) == first)
            else:
                return {
                    "action": "author-directly",
                    "reason": "no coding assistant is available for this task",
                }
        else:
            target = brief.resolve_target(ws, stage, "")
            extra_producers = driver_state.delivery_repair_producers(
                ws, table, stage=stage
            )
            chosen = stage_selection.select_stage(
                table,
                ws.state,
                stage,
                phases=target.phases,
                target=target.text,
                extra_producers=extra_producers,
                reading=reading,
                review_preference=profile.get("critic"),
            )
            if (
                chosen is None
                or reading.at_cutoff(chosen.tool, chosen.model)
            ):
                raise state.StateError(stage_selection.selection_hold_reason(table, ws.state, stage, reading=reading, review_preference=profile.get("critic")))
        request = orca_cli.new_request_id()
        result = f"{ws.prefix}/child-{request}.json"
        report = (
            documents.review_path(
                ws.state, slug, stage, phases, workspace_prefix=ws.prefix
            )
            if role == "critic"
            else ""
        )
        for name in files:
            if Path(name).is_absolute() or ".." in Path(name).parts or not name:
                raise state.StateError(
                    "delegate file scope must use repository-relative paths"
                )
        selection = {key: getattr(chosen, key) for key in ("tool", "model", "effort")}
        selection["requested_model"] = chosen.model
        child = {
            "request_id": request,
            "role": role,
            "stage": stage,
            "phases": list(phases),
            "run_seq": run["seq"],
            "input_sha": state.head(root),
            "input_fingerprint": fingerprint(ws),
            "files": list(files),
            "selection": selection,
            "result": result,
            "report": report,
            "status": "pending",
            "started": state.now(),
            "accepted": None,
            "verification_runs": verification_runs,
        }
        if op := events.operation.get():
            op.request, op.stage, op.revision = request, stage, child["input_fingerprint"]
        if role == "critic":
            child["files"] = [report]
            if stage == "plan-security-review":
                child["files"].append(f"{ws.prefix}/threat-model.md")
        if role == "critic":
            prompt = brief.render(
                root,
                ws,
                stage,
                tool=chosen.tool,
                model=chosen.model,
                provider=stage_selection.tool_provider(
                    table, chosen.tool, chosen.model
                ),
                effort=chosen.effort,
                target=target,
                completion="",
                lead_critic=child,
            )
        else:
            prompt = (
                f"Perform only this bounded coding task in the current worktree: {prompt}\n"
                f"Permitted files: {', '.join(files) or 'product files needed by this task'}. "
                "The Lead owns lifecycle records and the Git index. Return edits and a summary; run no lifecycle "
                "command, stage no file, and make no commit. On a record-write collision return evidence to the Lead."
            )
        harness = table.harness(chosen.tool)
        argv = harness.headless_argv(chosen.model, chosen.effort, prompt)
        if argv and chosen.tool == "antigravity":
            argv = antigravity_trust_argv(root, argv)
        if not argv:
            raise state.StateError("the selected child has no headless command")
        runtime = local(ws)
        log = str(control_path(ws).parent / f".critic-{request}.log")
        runtime.setdefault("children", {})[request] = {
            "log": log,
            "owner_id": ws.state["lead"]["owner"]["id"],
            "before": input_files(ws, result=result),
            "reviewed_tree": affected.tree_hash(root, slug) if role == "critic" else "",
            "reviewed_tracked_tree": affected.tree_hash(root, slug, tracked_only=True) if role == "critic" else "",
            "writer_children": [],
        }
        if op and role == "critic":
            op.revision = runtime["children"][request]["reviewed_tree"]
        save_local(ws, runtime)
        ws.state["lead"]["children"].append(child)
        checkpoint(ws, write_closed=True)
        ready_read, ready_write = os.pipe()
        command = [
            sys.executable,
            str(Path(critic_process.__file__).resolve()),
            "--ready-fd",
            str(ready_write),
            "--run",
            runtime["owner_id"],
            "--request",
            request,
            "--log",
            str(root / log),
            "--orca",
            str(orca_cli.Orca().executable),
            "--lead-root",
            str(root),
            "--lead-slug",
            slug,
            "--lead-terminal",
            str(runtime.get("terminal") or ""),
            "--",
            *argv,
        ]
        environment = {
            k: v
            for k, v in os.environ.items()
            if k
            not in (
                "CODEX_THREAD_ID",
                "CLAUDE_CODE_SESSION_ID",
                "CLAUDE_EFFORT",
                "ANTIGRAVITY_CONVERSATION_ID",
                runtime_identity.GROK_SESSION,
                "ORCA_TERMINAL_HANDLE",
            )
        }
        environment.update(
            {
                runtime_identity.LAUNCH_TOOL: chosen.tool,
                runtime_identity.LAUNCH_MODEL: chosen.model,
                runtime_identity.LAUNCH_EFFORT: chosen.effort,
            }
        )
        try:
            with (root / log).open("x", encoding="utf-8") as stream:
                subprocess.Popen(
                    command,
                    cwd=root,
                    env=environment,
                    stdin=subprocess.DEVNULL,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    pass_fds=(ready_write,),
                )
        except OSError:
            return _fail_child(ws, child, "spawn")
        finally:
            os.close(ready_write)
            try:
                if select.select([ready_read], [], [], 5)[0]:
                    os.read(ready_read, 5)
            finally:
                os.close(ready_read)
        return {
            "request_id": request,
            "role": role,
            "selection": selection,
            "state": child_state(ws, child),
            "quota": reading.facts(chosen.tool, chosen.model),
            **diagnostics,
        }


def measured_child(ws: state.Workspace, child: dict[str, Any]) -> dict[str, Any]:
    """Read the exact session emitted by this process, never agent-declared usage."""
    runtime = local(ws)["children"][child["request_id"]]
    log = ws.root / runtime["log"]
    tool = child["selection"]["tool"]
    events = collector._json_lines(log)
    sessions = {
        str(e.get("thread_id") or e.get("session_id") or "")
        for e in events
        if e.get("type") == "thread.started" or e.get("subtype") == "init"
    }
    sessions.discard("")
    if tool == "antigravity":
        source = collector.antigravity_result(
            log.read_text(encoding="utf-8", errors="replace")
        )
        session = source.session if not source.error else ""
        variable = "ANTIGRAVITY_CONVERSATION_ID"
    else:
        session = next(iter(sessions)) if len(sessions) == 1 else ""
        variable = {
            "codex": "CODEX_THREAD_ID",
            "claude-code": "CLAUDE_CODE_SESSION_ID",
            "grok": runtime_identity.GROK_SESSION,
        }.get(tool, "")
    identity = runtime_identity.resolve(ws.root, tool, {variable: session}).identity
    usage = None
    if tool in ("codex", "claude-code") and session:
        measured = collector.registered_usage(
            ws.root,
            {"id": session, "tool": tool, "model": child["selection"]["model"]},
            table=policy.load(ws.root),
        )
        usage = measured.get("usage")
    elif tool in collector.LOG_READERS:
        usage, _ = collector.log_usage(ws.root, tool, log)
        if usage:
            usage["served_model"] = (
                None if identity.model == "unknown" else identity.model
            )
            usage["provider"] = (
                None if identity.provider == "unknown" else identity.provider
            )
    return {
        "identity": {"tool": tool, **asdict(identity)},
        "session": session,
        "usage": usage,
    }


def _result_digest(result: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(result, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def artifact_dir(ws: state.Workspace, request: str) -> Path:
    return control_path(ws).parent / "artifacts" / request


def finalize_child(root: Path, slug: str, request: str) -> dict[str, Any]:
    """The exited supervisor writes a request-bound result outside the record."""
    path = workspace.workspace_dir(root, slug) / driver_state.STATE_FILE
    with driver_state.coordination_lock(path):
        ws = state.load(root, slug)
        child = child_for(ws, request)
        result = root / child["result"]
        if result.is_file():
            return json.loads(result.read_text(encoding="utf-8"))
        return _finalize_child(root, slug, request)


def _finalize_child(root: Path, slug: str, request: str, *, lazy: bool = False) -> dict[str, Any]:
    ws = state.load(root, slug)
    child = child_for(ws, request)
    condition = child_state(ws, child)
    if condition not in ("completed", "failed"):
        raise state.StateError("the child has no exact exit proof")
    runtime = local(ws)["children"][request]
    before = runtime["before"]
    after = input_files(ws, result=child["result"])
    changed = sorted(
        name
        for name in before.keys() | after.keys()
        if before.get(name) != after.get(name)
    )
    report_bytes = b""
    directory = artifact_dir(ws, request)
    directory.mkdir(parents=True, exist_ok=True)
    if child["role"] == "critic":
        for name in child["files"] or [child["report"]]:
            output = root / name
            if output.is_file() and not output.is_symlink():
                raw = output.read_bytes()
                install._atomic_write_bytes(directory / output.name, raw, mode=0o600)
                if name == child["report"]:
                    report_bytes = raw
    measured = measured_child(ws, child)
    text = report_bytes.decode("utf-8", errors="replace")
    verdict = review_import.verdict_of(text, child["stage"]) if text else ""
    value = {
        "request_id": request,
        "input_sha": child["input_sha"],
        "input_fingerprint": child["input_fingerprint"],
        "output_fingerprint": file_digest(after),
        "changed_paths": changed,
        "completion": condition,
        "identity": measured["identity"],
        "session_digest": collector.session_digest(
            child["selection"]["tool"], measured["session"]
        ),
        "usage": measured["usage"],
        "report_digest": hashlib.sha256(report_bytes).hexdigest() if report_bytes else "",
        "reviewed_tree": (
            runtime.get("reviewed_tree") or "unknown"
            if child["role"] == "critic" else affected.tree_hash(root, slug)
        ),
        "exit_sha": state.head(root),
        "lazy": lazy,
        "verdict": verdict,
        "ended": state.now(),
    }
    tracked = runtime.get("reviewed_tracked_tree")
    if tracked and tracked != "unknown" and tracked != value["reviewed_tree"]:
        value["reviewed_tracked_tree"] = tracked
    payload = json.dumps(value, indent=2) + "\n"
    workspace.write_text_atomically(directory / "result.json", payload)
    workspace.write_text_atomically(root / child["result"], payload)
    return value


def _failed_result(ws: state.Workspace, child: dict[str, Any]) -> dict[str, Any]:
    return {"request_id": child["request_id"], "state": "failed",
            "failure": child["failure"], "next_command": pending(ws)["next_command"]}


def _fail_child(ws: state.Workspace, child: dict[str, Any], reason: str, *,
                text: str = "", **facts: Any) -> dict[str, Any]:
    """Only a proved exit or a failed spawn may release this reservation."""
    request = child["request_id"]
    failure = {"reason": reason, **facts}
    if child["role"] == "critic" and reason != "spawn":
        failure["drafts"] = review_import.concrete_drafts(text, request)
        report = ws.root / child["report"]
        archive = report.with_name(f"{child['stage']}-attempt-{request}.md")
        if report.exists() or report.is_symlink():
            if archive.exists() or archive.is_symlink():
                raise state.StateError("Preserve both attempt reports before retrying.", requirement="saved-work-kept")
            report.rename(archive)
        if archive.exists():
            failure["archive"] = str(archive.relative_to(ws.root))
    child.update(status="failed", failure=failure)
    checkpoint(ws, write_closed=True)
    return _failed_result(ws, child)


def _child_usage(ws: state.Workspace, child: dict[str, Any], result: dict[str, Any],
                 measured: dict[str, Any]) -> str:
    identity = measured["identity"]
    digest = collector.session_digest(identity["tool"], measured["session"]) or result["session_digest"]
    # Without a session, the full request UUID fits the usage ref without hyphens.
    ref = (
        session_usage_ref(identity["tool"], digest)
        if digest else child["request_id"].replace("-", "")
    )
    store_session_usage(
        ws, ref=ref, tool=identity["tool"], session=measured["session"],
        usage=_cumulative(result["usage"], measured["usage"]),
        started=child["started"], ended=result["ended"], effort=identity["effort"],
    )
    return ref


def child_command(root: Path, slug: str, request: str, action: str, *, supplement: dict[str, Any] | None = None) -> dict[str, Any]:
    from adlc import control

    path = workspace.workspace_dir(root, slug) / driver_state.STATE_FILE
    with driver_state.coordination_lock(path):
        ws = state.load(root, slug)
        require_writer(ws)
        child = child_for(ws, request)
        if op := events.operation.get():
            op.stage, op.revision = child["stage"], child["input_fingerprint"]
        if child["status"] == "failed":
            return _failed_result(ws, child)
        runtime = local(ws)
        native = runtime.get("children", {}).get(request)
        if op and native and native.get("reviewed_tree"):
            op.revision = native["reviewed_tree"]
        if native:
            process = critic_process.identity(
                (root / native["log"]).with_suffix(".process.json"),
                native["owner_id"],
                request,
            )
            processes = worker_observation._processes()
            if process and processes is not None:
                worker_observation.remember_children(
                    process["pid"],
                    process["pid_started"],
                    native.setdefault("writer_children", []),
                    processes,
                )
                save_local(ws, runtime)
        if child["accepted"] is not None:
            path = root / child["result"]
            if path.is_file():
                raw = path.read_bytes()
                try:
                    obj = json.loads(raw)
                except ValueError:
                    raise state.StateError("The accepted child artifact is unreadable.") from None
                # Old acceptances used the exact JSON bytes before formatting hooks.
                pretty = json.dumps(obj, indent=2).encode()
                encodings = (raw, pretty, pretty + b"\n", json.dumps(obj).encode())
                valid = {_result_digest(obj), *(hashlib.sha256(b).hexdigest() for b in encodings)}
                if child["accepted"]["result_digest"] not in valid:
                    raise state.StateError("The accepted child artifact changed.", requirement="saved-work-kept")
            return {"request_id": request, "accepted": child["accepted"]}
        condition = child_state(ws, child)
        if action == "wait" or condition not in ("completed", "failed"):
            return {"request_id": request, "state": condition}
        result_path = root / child["result"]
        directory = artifact_dir(ws, request)
        mirror = directory / "result.json"
        lazy = not result_path.is_file() and not mirror.is_file()
        if not result_path.is_file() and mirror.is_file():
            workspace.write_text_atomically(result_path, mirror.read_text())
        result = (
            json.loads(result_path.read_text(encoding="utf-8"))
            if result_path.is_file()
            else _finalize_child(root, slug, request, lazy=True)
        )
        if any(
            result.get(key) != child[key]
            for key in ("request_id", "input_sha", "input_fingerprint")
        ):
            raise state.StateError(
                "the result belongs to another request or input revision"
            )
        runtime = local(ws)["children"][request]
        current_files = input_files(ws, result=child["result"])
        captured = mirror.is_file()
        if captured and result != json.loads(mirror.read_text()):
            raise state.StateError("The child result differs from the saved exit evidence.", requirement="saved-work-kept")
        removed = contributed = ambiguous = False
        if child["role"] == "delegate":
            # The edits are already on disk. Accept only records the contribution.
            # Without an exit snapshot, count any remaining diff for reviewer selection.
            restored = current_files == runtime["before"]
            removed = restored and bool(result["changed_paths"])
            contributed = not restored and (not captured or bool(result["changed_paths"]))
        else:
            allowed = child["files"] or [child["report"]]
            outside = set(result["changed_paths"]).difference(allowed)
            if not captured:
                changed = sorted(name for name in runtime["before"].keys() | current_files.keys()
                                 if runtime["before"].get(name) != current_files.get(name))
                if (outside or state.head(root) != child["input_sha"]
                        or file_digest(current_files) != result.get("output_fingerprint")
                        or result["changed_paths"] != changed):
                    raise state.StateError(
                        "The uncaptured review does not match the checkout or assigned files.",
                        requirement="saved-work-kept",
                    )
            elif lazy or result.get("lazy"):
                ambiguous = bool(outside) or result["exit_sha"] != child["input_sha"]
        measured = measured_child(ws, child)
        tool = child["selection"]["tool"]
        digest = collector.session_digest(tool, measured["session"])
        if (measured["identity"]["tool"] != tool or result["identity"]["tool"] != tool
                or (digest and result["session_digest"] and digest != result["session_digest"])):
            raise state.StateError("The child measurement belongs to a different session or tool.")
        if result["usage"] != measured["usage"] or digest != result["session_digest"]:
            events.record_reason("usage-measured")
        if measured["identity"]["model"] == policy.UNKNOWN and result["identity"]["model"] != policy.UNKNOWN:
            measured["identity"] = result["identity"]
        report = root / child["report"] if child["report"] else None
        report_text = ""
        if report is not None:
            original = directory / report.name if captured else report
            raw = original.read_bytes() if original.is_file() else b""
            report_text = raw.decode("utf-8", errors="replace")
            if not captured:
                raw = report_text.replace("\r\n", "\n").encode()
                result["reviewed_tree"] = affected.tree_hash(root, slug)
            if result["report_digest"] != (hashlib.sha256(raw).hexdigest() if raw else ""):
                raise state.StateError("The captured report does not match its digest.", requirement="saved-work-kept")
            if not report.is_file() or report.is_symlink() or report.read_bytes() != raw:
                events.record_reason("report-unchanged")
            if captured and (state.head(root) != child["input_sha"]
                             or result["reviewed_tree"] != affected.tree_hash(root, slug)):
                events.warn("review-covers-delivery", "The checkout changed after review.",
                            "Review changed product inputs before delivery.")
        if result["completion"] != condition:
            raise state.StateError("The recorded outcome differs from the child exit.")
        identity = measured["identity"]
        if identity["model"] == policy.UNKNOWN:
            identity["provider"] = policy.UNKNOWN
        if policy.UNKNOWN in (identity["model"], identity["provider"]):
            events.record_reason("reviewer-identity")
        unusable = report is not None and not review_import.readable(report_text)
        imported = None
        if child["role"] == "critic" and condition == "completed" and not ambiguous and not unusable:
            imported = review_import.review_entry(ws, child, result, report_text, supplement)
            if report is not None and (not report.is_file() or report.is_symlink() or report.read_bytes() != raw):
                imported["report_changed"] = True
            # Document approvals have no later product-tree coverage check.
            subject = {
                "spec-review": "spec.md",
                "plan-review": "plan.md",
                "plan-security-review": "plan.md",
            }.get(child["stage"])
            if captured and subject and imported["verdict"] in review_import.POSITIVE[child["stage"]]:
                document = f"{ws.prefix}/{subject}"
                ambiguous = runtime["before"].get(document) != current_files.get(document)
        if condition == "failed" or ambiguous or unusable:
            if contributed and action != "accept":
                return {**result, "state": "pending", "next_command": f"./adlc child accept {slug} {request}"}
            reason = "unproved-scope" if ambiguous else "exit" if condition == "failed" else "unusable"
            return _fail_child(
                ws, child, reason, text=report_text, producer=identity,
                usage_ref=_child_usage(ws, child, result, measured), contributed=contributed,
                removed_input_fingerprint=file_digest(current_files) if removed else "",
            )
        if action == "collect":
            return {**result, **({"review": imported} if imported else {})}
        entry_seq = None
        if child["role"] == "critic":
            if not imported:
                raise state.StateError("A failed critic cannot supply a completed review.")
            effective_verdict = imported["verdict"]
            imported["verification_runs"] = check_review_evidence(ws, child, effective_verdict)
            from adlc import verify

            verify.missing_evidence_citation_problems(
                ws, child["report"], child["stage"], child["started"], result["ended"],
                imported=imported,
            )
            table = policy.load(root)
            verdict = stage_selection.verdict_of(
                table,
                ws.state,
                child["stage"],
                tool=identity["tool"],
                model=identity["model"],
                effort=identity["effort"],
                provider=identity["provider"],
                phases=tuple(child["phases"]),
                extra_producers=driver_state.delivery_repair_producers(
                    ws, table, stage=child["stage"]
                ),
            )
            if verdict.same_provider_as_producer or verdict.producer_unproved or identity["provider"] == policy.UNKNOWN:
                events.record_reason("critic-independent")
                imported["independent"] = False
            token = _accepting.set(request)
            try:
                control.finish(
                    ws,
                    state.now(),
                    tool=identity["tool"],
                    model=identity["model"],
                    provider=identity["provider"],
                    effort=identity["effort"],
                    verdict=effective_verdict,
                    imported_review=imported,
                    notes="Imported the bound child review.",
                    phases=tuple(child["phases"]),
                    review=child["report"],
                    declared={"threat_model": f"{ws.prefix}/threat-model.md"}
                    if child["stage"] == "plan-security-review"
                    else None,
                )
            finally:
                _accepting.reset(token)
            entry_seq = ws.state["history"][-1]["seq"]
        usage_ref = _child_usage(ws, child, result, measured)
        child["status"] = "accepted"
        child["accepted"] = {
            "result_digest": _result_digest(result),
            "producer": identity,
            "usage_ref": usage_ref,
            "entry_seq": entry_seq,
            "contributed": contributed,
            "removed_input_fingerprint": file_digest(current_files)
            if removed
            else "",
        }
        token = _accepting.set(request)
        try:
            checkpoint(ws, write_closed=True)
        finally:
            _accepting.reset(token)
        return {"request_id": request, "accepted": child["accepted"]}


def check_review_evidence(
    ws: state.Workspace, child: dict[str, Any], verdict: str
) -> list[dict[str, Any]]:
    """Keep the bound outcomes separate from the critic's verdict."""
    from adlc import verify

    runs, _ = verify._load_records(verify._records_path(ws.root, ws.slug))
    by_number = {r["seq"]: r for r in runs}
    evidence = []
    for seq in child["verification_runs"]:
        run = by_number.get(seq)
        if not run or (run.get("scope") != "static" and (
            run.get("stage") != child["stage"] or (
                child.get("run_seq") and run.get("stage_run") not in (None, child["run_seq"])
            )
        )):
            raise state.StateError("The review needs its own bound verification runs.")
        if run["scope"] == "static":
            status = "passed" if run.get("passed") else "failed"
        elif run.get("required_selection_complete") is not True:
            status = "incomplete"
        elif verify.review_check_gaps(run):
            status = "failed"
        else:
            status = run.get("result") or "incomplete"
        evidence.append({"seq": seq, "scope": run["scope"], "result": status})
    if not evidence:
        raise state.StateError("The review has no bound verification evidence.")
    gaps = [r["seq"] for r in evidence if r["result"] != "passed"]
    if gaps and verdict not in review_import.NEGATIVE:
        events.warn("tests-before-review", f"Failed or incomplete verification runs {gaps}.",
                    "Check the failed cases and run the missing checks before delivery.")
    return evidence


def reviewed_families(ws: state.Workspace) -> set[str]:
    families = {
        entry.get("provider") or "unknown"
        for entry in ws.state.get("history") or []
        if str(entry.get("stage") or "").endswith("review")
    }
    return families


def collect_owner_usage(
    ws: state.Workspace, *, owner: dict[str, Any] | None = None, session: str = ""
) -> None:
    owner = owner or ws.state["lead"]["owner"]
    tool = owner["tool"]
    session = (
        session
        or collector.own_session(tool)
        or os.environ.get(
            "ANTIGRAVITY_CONVERSATION_ID"
            if tool == "antigravity"
            else runtime_identity.GROK_SESSION,
            "",
        )
    )
    measured = collector.registered_usage(
        ws.root,
        {"id": session, "tool": tool, "model": owner["model"]},
        table=policy.load(ws.root),
    )
    ref = session_usage_ref(tool, owner["session_digest"])
    store_session_usage(
        ws,
        ref=ref,
        tool=tool,
        session=session,
        usage=measured.get("usage"),
        started=measured.get("started") or state.now(),
        ended=measured.get("ended") or state.now(),
        effort=owner["effort"],
    )


def session_usage_ref(tool: str, digest: str) -> str:
    """Keep valid saved refs and fit longer harness names in the record token."""
    ref = f"session-{tool}-{digest}"
    return ref if execution.REF_TOKEN.fullmatch(ref) else f"{tool}-{digest}"


def _cumulative(old: Any, new: Any) -> Any:
    if not old:
        return new
    merged = dict(new or old)
    for key, previous in old.items():
        latest = merged.get(key)
        if previous is not None and (
            latest is None or (key in execution.USAGE_MEASURES and latest < previous)
        ):
            merged[key] = previous
    if merged != new:
        events.record_reason("usage-measured")
    return merged


def store_session_usage(
    ws: state.Workspace,
    *,
    ref: str,
    tool: str,
    session: str,
    usage: Any,
    started: str,
    ended: str,
    effort: str,
) -> None:
    previous = next(
        (
            row
            for row in ws.state.get("execution") or []
            if row.get("kind") == "agent" and row.get("ref") == ref
        ),
        None,
    )
    if previous:
        usage = _cumulative(previous.get("usage"), usage)
        started = min(started, previous["started"])
        ended = max(ended, previous["ended"])
    if usage:
        collector.append_session_total(
            ws.state,
            started=started,
            ended=ended,
            ref=ref,
            source=tool,
            usage=usage,
            session=session,
            effort=effort,
        )
    elif previous is None:
        collector.append_row(
            ws.state,
            started=started,
            ended=ended,
            ref=ref,
            source=tool,
            usage=None,
            session=session,
        )


def run_identity_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    """Return a run row without mutable Antigravity author wait availability."""
    if (
        row.get("kind") == "run"
        and row.get("tool") == "antigravity"
        and row.get("stage") not in workflow_rules.CRITIC_STAGES
    ):
        return {k: v for k, v in row.items() if k != "question_waits"}
    return dict(row)


def launch_text(
    table: policy.Policy,
    selection: stage_selection.Selection,
    *,
    root: Path,
    argv: tuple[str, ...] = (),
) -> str:
    """The one shell-typed value: the complete argv, quoted once.

    The launch values let `./adlc` name the model and effort a harness cannot
    report. A Codex launch loads the worker hooks; an explicit argv already
    holds what it loads.
    """
    if not argv:
        argv = table.launch_argv(selection.tool, selection.model, selection.effort)
        if selection.tool == "codex":
            argv = codex_hook_argv(root, argv)
        elif selection.tool == "antigravity":
            argv = antigravity_trust_argv(root, argv)
    grok_session = _grok_session_from_argv(argv) if selection.tool == "grok" else ""
    prefix = (
        "env",
        *((f"{runtime_identity.GROK_SESSION}={grok_session}",) if grok_session else ()),
        f"{runtime_identity.LAUNCH_TOOL}={selection.tool}",
        f"{runtime_identity.LAUNCH_MODEL}={selection.model}",
        f"{runtime_identity.LAUNCH_EFFORT}={selection.effort}",
    )
    return shlex.join((*prefix, *argv))


def _grok_session_from_argv(argv: tuple[str, ...]) -> str:
    for index, token in enumerate(argv):
        if token in ("--session-id", "-s", "--resume", "-r") and index + 1 < len(argv):
            candidate = argv[index + 1]
            if SESSION_ID.fullmatch(candidate):
                return candidate
        for flag in ("--session-id=", "--resume="):
            if token.startswith(flag):
                candidate = token.removeprefix(flag)
                if SESSION_ID.fullmatch(candidate):
                    return candidate
    return ""


#: The Codex hooks that `codex_hook_argv` loads for every agent ADLC launches.
CODEX_WORKER_HOOKS = ".codex/adlc-worker.hooks.json"


def _hook_toml(value: Any) -> str:
    """Encode the native JSON hook definition as an inline TOML CLI value."""
    if isinstance(value, dict):
        return (
            "{"
            + ",".join(json.dumps(k) + "=" + _hook_toml(v) for k, v in value.items())
            + "}"
        )
    if isinstance(value, list):
        return "[" + ",".join(_hook_toml(v) for v in value) + "]"
    return json.dumps(value)


def antigravity_trust_argv(root: Path, argv: tuple[str, ...]) -> tuple[str, ...]:
    """Trust the active worktree for one Antigravity session without writing settings.json.

    Antigravity CLI prompts for workspace trust on every new worktree path
    (parent-directory trust does not inherit). Passing `--settings` inline
    grants session-scoped trust for the worktree on both local and remote
    machines without modifying the operator's permanent trust list.
    """
    if (
        not argv
        or "--settings" in argv
        or any(token.startswith("--settings=") for token in argv)
    ):
        return argv
    paths = list(dict.fromkeys((str(root), str(root.resolve()))))
    payload = json.dumps({"trustedWorkspaces": paths}, separators=(",", ":"))
    return (argv[0], "--settings", payload, *argv[1:])


def codex_hook_argv(root: Path, argv: tuple[str, ...]) -> tuple[str, ...]:
    """Load the checkout's `CODEX_WORKER_HOOKS` for one Codex invocation. It
    bypasses hook trust for itself only, so it starts without a hook review;
    the repository has no Codex project hook, so a manual session shows none
    either. Only a leading `./adlc` word changes, to the checkout's own
    executable, so a shell guard after it stays shell text.
    """
    root = root.resolve()
    quoted_launcher = shlex.quote(str(root / ".adlc" / "local" / "bin" / "adlc"))
    hooks = json.loads((root / CODEX_WORKER_HOOKS).read_text())["hooks"]
    for groups in hooks.values():
        for group in groups:
            for handler in group["hooks"]:
                command = handler["command"]
                if command.startswith("./adlc "):
                    rest = command.removeprefix("./adlc ").strip()
                    handler["command"] = (
                        f"if [ -x {quoted_launcher} ]; then "
                        f"exec {quoted_launcher} {rest}; fi"
                    )
    if "--dangerously-bypass-hook-trust" not in argv:
        argv = (*argv, "--dangerously-bypass-hook-trust")
    if "features.hooks=true" not in argv:
        argv = (*argv, "-c", "features.hooks=true")
    return (*argv, "-c", "hooks=" + _hook_toml(hooks))
