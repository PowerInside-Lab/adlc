"""One persistent author owns a Lead feature's validated lifecycle writes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import select
import shutil
import stat
import subprocess
import sys
from contextvars import ContextVar
from dataclasses import asdict
from pathlib import Path
from typing import Any

from adlc import (
    chooser,
    collector,
    config,
    coordination,
    critic_process,
    documents,
    execution,
    git_common_dir,
    install,
    lifecycle,
    orca_cli,
    policy,
    quota,
    runtime_identity,
    stage_selection,
    state,
    worker_observation,
    workflow_rules,
    workspace,
)

LOCAL_FILE = ".lead.json"
_claim: ContextVar[tuple[str, str] | None] = ContextVar("lead_claim", default=None)
_accepting: ContextVar[str] = ContextVar("lead_accepting", default="")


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


def local(ws: state.Workspace) -> dict[str, Any]:
    path = ws.directory / LOCAL_FILE
    if not path.exists() and not has_control(ws):
        return {}
    saved = control_state(ws)
    try:
        if path.read_bytes() != json.dumps(saved["runtime"]).encode():
            raise ValueError("the runtime copy changed")
        if saved.get("files") is not None and saved["files"] != control_files(ws):
            raise ValueError("a lifecycle control file changed during child work")
        return saved["runtime"]
    except (OSError, ValueError):
        raise state.StateError(
            "the Lead control files differ from their independent saved evidence",
            "retain the changed files for inspection and restore the saved control files before continuing",
        ) from None


def save_local(ws: state.Workspace, value: dict[str, Any]) -> None:
    path = control_path(ws)
    if path.exists() or (ws.directory / LOCAL_FILE).exists():
        local(ws)
        saved = control_state(ws)
    else:
        saved = {"files": None}
    ws.directory.mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    critic_process.save(ws.directory / LOCAL_FILE, value)
    critic_process.save(path, {**saved, "runtime": value})


def record_saved(ws: state.Workspace, files: dict[str, str | None]) -> None:
    """Retain the owner's rendered bytes, never a child's intervening disk edit."""
    if not enabled(ws.state):
        return
    saved = control_state(ws)
    saved["files"] = (
        files
        if any(
            child.get("status") != "accepted"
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
        or (pid, started) != (runtime.get("pid"), runtime.get("pid_started"))
    ):
        raise state.StateError(
            "only the current Lead can write this feature's lifecycle record",
            f"resume the saved owner with `./adlc lead resume {ws.slug}`; "
            "children return their results to that owner",
        )


def register_command(ws: state.Workspace) -> None:
    """Keep an exact CLI writer visible if its parent agent exits during work."""
    require_writer(ws)
    if not enabled(ws.state):
        return
    with coordination.coordination_lock(ws.directory / coordination.STATE_FILE):
        current = state.load(ws.root, ws.slug)
        require_writer(current)
        runtime = local(current)
        processes = worker_observation._processes()
        if processes is None:
            raise state.StateError(
                "the current command's writer process cannot be observed"
            )
        writer = coordination.Assignment(
            stage="lead",
            pid=runtime["pid"],
            pid_started=runtime["pid_started"],
            writer_children=runtime.get("writer_children", []),
        )
        worker_observation.remember_children(writer, processes)
        runtime["writer_children"] = writer.writer_children
        save_local(current, runtime)


def check_save(ws: state.Workspace) -> None:
    """Check the current disk owner under state.save's record lock."""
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
        any(c.get("status") != "accepted" for c in old.get("children", []))
        and not _accepting.get()
    ):

        def protected(record: dict[str, Any]) -> tuple[Any, ...]:
            return (
                record.get("history"),
                record.get("phases"),
                [
                    row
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
            for child in proposed.get("children") or []:
                if (
                    child["run_seq"] == prior_run["seq"]
                    and child.get("accepted")
                    and child["accepted"]["entry_seq"] is None
                ):
                    child["accepted"]["entry_seq"] = completed
        for row in ([run] if run else []) + entries:
            if row["seq"] not in session["run_seqs"]:
                session["run_seqs"].append(row["seq"])
            for phase in row.get("phases") or []:
                if phase not in session["phase_ids"]:
                    session["phase_ids"].append(phase)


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
            if child.get("status") != "accepted"
        ],
    }
    active = next(
        (
            child
            for child in ws.state["lead"]["children"]
            if child["status"] != "accepted"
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
    elif (
        not run
        and not questions
        and not owed
        and not derived.stage
        and ws.state.get("status") == "closed"
    ):
        answer["pending_action"] = "complete the existing delivery procedure"
        answer["next_command"] = f"./adlc merge {ws.slug}"
    return answer


def _closed_idle(ws: state.Workspace) -> bool:
    """True when a closed Lead feature has no open run or unaccepted child."""
    return (
        ws.state.get("status") == "closed"
        and lifecycle.open_run(ws.state) is None
        and not any(
            c.get("status") != "accepted"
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
        live_children = [
            item
            for item in runtime.get("writer_children", [])
            if (observed := processes.get(item["pid"])) is not None
            and observed[1] == item["started"]
        ]
        writer = coordination.Assignment(
            stage="lead",
            pid=runtime["pid"],
            pid_started=runtime["pid_started"],
            writer_children=live_children,
        )
        worker_observation.remember_children(writer, processes)
        runtime["writer_children"] = writer.writer_children
        save_local(ws, runtime)
    if persist:
        state.save(ws)
    elif (ws.root / ".adlc").is_dir():
        install.sync_open_run_state(ws.root, ws)
    return snapshot


def release_state(ws: state.Workspace) -> str:
    """A lost binding or reused PID cannot establish writer exit."""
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
    for item in [
        {"pid": runtime["pid"], "started": runtime["pid_started"]},
        *runtime.get("writer_children", []),
    ]:
        observed = processes.get(item["pid"])
        if observed:
            if observed[1] != item["started"]:
                return "unresolved"
            if not worker_observation._harness_service(observed[2]):
                return "running"
    if any(
        c.get("status") != "accepted"
        and child_state(ws, c) in ("running", "unresolved")
        for c in ws.state["lead"]["children"]
    ):
        return "unresolved"
    return "exited"


def delivery_self_hold(ws: state.Workspace) -> bool:
    """True when the current caller is the Lead owner itself delivering a closed
    feature with no open stage run and no active or unresolved ADLC children.

    Concurrent ADLC commands are already serialized by `runtime.activation(root)`;
    background application processes (such as a worktree dev server kept running
    for browser E2E checks) do not block the Lead's own delivery activation.
    """
    if not enabled(ws.state) or ws.state.get("status") != "closed":
        return False
    if lifecycle.open_run(ws.state) is not None:
        return False
    try:
        require_writer(ws)
    except state.StateError:
        return False
    if any(
        c.get("status") != "accepted"
        and child_state(ws, c) in ("running", "unresolved")
        for c in ws.state["lead"]["children"]
    ):
        return False
    return True


def resume(root: Path, slug: str) -> dict[str, Any]:
    """Claim once after exact writer reconciliation, then return the next action."""
    path = workspace.workspace_dir(root, slug) / coordination.STATE_FILE
    with coordination.coordination_lock(path):
        saved = coordination.DriverState.load(path, slug, str(root))
        ws = coordination._feature_record(root, slug, saved.start)
        if ws.path.is_file() and not enabled(ws.state):
            raise state.StateError(
                "an existing feature retains its saved execution mode"
            )
        if not enabled(ws.state) and saved.start.get("execution_mode") != "lead":
            raise state.StateError("this feature did not opt in to Lead mode")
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
                return {"owner": ws.state["lead"]["owner"], **checkpoint(ws)}
        selection = (
            local(ws).get("reservation")
            or (ws.state.get("lead") or {}).get("selection")
            or saved.start["lead"]
        )
        tool = selection["tool"]
        identity = runtime_identity.resolve(root, tool)
        observed, _, supplied = runtime_identity._measured(
            root, tool, os.environ, codex_root=None, home=None
        )
        digest, pid, started = caller(tool)
        if (
            not supplied
            or observed.model == "unknown"
            or observed.model != identity.identity.model
            or observed.model != selection["model"]
            or (
                selection.get("effort")
                and identity.identity.effort != selection["effort"]
            )
            or not digest
            or not pid
        ):
            raise state.StateError(
                "Lead resume requires a measured session and exact native writer"
            )
        table = policy.load(root)
        excluded = reviewed_families(ws)
        if (
            identity.identity.provider in excluded
            or "unknown" in excluded
            or None in excluded
            or identity.identity.provider == "unknown"
            or tool in policy.runners_of(ws.state).excluded
        ):
            raise state.StateError(
                "a replacement Lead must be independent of prior critics"
            )
        old_id = str(((ws.state.get("lead") or {}).get("owner") or {}).get("id") or "")
        owner = {
            "id": orca_cli.new_request_id(),
            "tool": tool,
            **asdict(identity.identity),
            "session_digest": digest,
        }
        if not table.harness(tool) or not table.harness(tool).supports(
            owner["model"], owner["effort"]
        ):
            raise state.StateError(
                "the measured Lead identity is outside the current policy"
            )
        previous = local(ws)
        if (
            old_id
            and previous.get("native_session")
            and (ws.state.get("history") or lifecycle.open_run(ws.state))
        ):
            collect_owner_usage(
                ws, owner=ws.state["lead"]["owner"], session=previous["native_session"]
            )
        if (
            previous.get("terminal")
            and previous["terminal"] != orca_cli.in_orca_terminal()
        ):
            raise state.StateError("the caller is not the saved Lead launch terminal")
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
            checkpoint(ws, write_closed=True)
        except BaseException:
            save_local(ws, previous)
            raise
        finally:
            _claim.reset(token)
        return {"owner": owner, **lead["checkpoint"]}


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
) -> list[dict[str, str]]:
    """Build permitted identities before joint provider feasibility and ranking."""
    table = policy.load(root)
    runners = policy.runners_of(record)
    profile = config.load_config(root).lead.get(role, {})
    tools = (
        (
            (runners.build,)
            if runners.build
            else tuple(
                dict.fromkeys(
                    (
                        *table.build_harness,
                        *((profile["tool"],) if profile.get("tool") else ()),
                    )
                )
            )
        )
        if role != "critic"
        else (runners.review or table.reviewers)
    )
    if role == "delegate":
        tools = tuple(tool for tool in tools if tool in ("codex", "antigravity"))
    kind = (
        "specification"
        if role == "author"
        else "build"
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
            and table.provider_of(tool, candidate.model) != policy.UNKNOWN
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
            coordination.choose_start_build(root, str(record.get("slug") or ""), policy.load(root), reading)[1]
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
    """Recommend roles together; optional authors cannot consume the last critic."""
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
    authors = [a for a in authors if any(
        table.provider_of(c["tool"], c["model"]) != table.provider_of(a["tool"], a["model"])
        for c in critics
    )]
    for author in ranked_candidates(root, view, "author", authors, reading):
        provider = table.provider_of(author["tool"], author["model"])
        independent = [
            c for c in critics if table.provider_of(c["tool"], c["model"]) != provider
        ]
        if not independent:
            continue
        delegate = None
        permitted_delegates = []
        for candidate in delegates:
            family = table.provider_of(candidate["tool"], candidate["model"])
            remaining = [
                c
                for c in independent
                if table.provider_of(c["tool"], c["model"]) != family
            ]
            if remaining:
                permitted_delegates.append(candidate)
        if permitted_delegates:
            delegate = ranked_candidates(root, view, "delegate", permitted_delegates, reading)[0]
            independent = [c for c in independent if table.provider_of(c["tool"], c["model"]) != table.provider_of(delegate["tool"], delegate["model"])]
        critic = ranked_candidates(root, view, "critic", independent, reading)[0]
        return {
            "author": author,
            "delegate": delegate,
            "critic": critic,
            "reason": "quota room per active assignment when every reading exists, else active work; then repository preference then policy order; optional delegation preserves an independent critic",
        }
    raise state.StateError(
        "no eligible Lead and independent critic pairing under the saved restrictions, installation, and quota",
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
        accepted = child.get("accepted") or {}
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

    Excludes every provider family that has already reviewed the feature and
    requires at least one remaining eligible critic outside the union of all
    authoring families (existing authors plus the replacement).
    """
    table = policy.load(root)
    existing_authors = author_families(ws, table)
    if policy.UNKNOWN in existing_authors:
        raise state.StateError(
            "an existing author's provider family is unproved; no replacement was started"
        )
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
        provider = table.provider_of(requested["tool"], requested["model"])
        if requested["tool"] in runners.excluded:
            raise state.StateError(
                f"replacement Lead harness {requested['tool']!r} is excluded on this feature"
            )
        if reading.at_cutoff(requested["tool"], requested["model"]):
            raise state.StateError(
                "the requested replacement Lead model is at its quota cutoff"
            )
        if provider == policy.UNKNOWN or provider in previous_critics:
            raise state.StateError(
                "a replacement Lead must be independent of prior critics"
            )
        author_union = existing_authors | {provider}
        if not any(
            table.provider_of(c["tool"], c["model"]) not in author_union
            for c in critics
        ):
            raise state.StateError(
                "the requested replacement Lead leaves no eligible independent critic under current policy and quota"
            )
        return requested
    if not allow_override and saved.start.get("lead_explicit"):
        raise state.StateError(
            "the explicitly selected Lead model is unavailable",
            f"run `./adlc lead replace {ws.slug} [--lead <harness[:model]>]` to authorize a replacement Lead",
        )
    authors = role_candidates(root, view, "author", reading, need=need)
    eligible = []
    for author in authors:
        provider = table.provider_of(author["tool"], author["model"])
        if provider in previous_critics or provider == policy.UNKNOWN:
            continue
        author_union = existing_authors | {provider}
        if any(
            table.provider_of(c["tool"], c["model"]) not in author_union
            for c in critics
        ):
            eligible.append(author)
    if not eligible:
        raise state.StateError(
            "no eligible replacement Lead model is available under current policy, critic independence, and quota"
        )
    return ranked_candidates(root, view, "author", eligible, reading)[0]


def prepare_start(root: Path, slug: str, saved: Any, *, orca: Any) -> None:
    """Save one request judgment before the launch lock and preserve its cause."""
    validate_preferences(root)
    if saved.start.get("lead_assessment"):
        return
    evidence = coordination._specification_assessment(
        root, slug, saved.start, lambda: orca
    )
    record = coordination._feature_record(root, slug, saved.start).state
    answer = (
        chooser.assess_request(
            root, evidence["evidence"], excluded=policy.runners_of(record).excluded
        )
        if evidence["evidence_available"]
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
    saved.save(workspace.workspace_dir(root, slug) / coordination.STATE_FILE)


def selection_view(record: dict[str, Any], start: dict[str, Any]) -> dict[str, Any]:
    """Automatic startup choices are recommendations, not explicit restrictions."""
    view = {**record, "runners": dict(record.get("runners") or {})}
    if not coordination.operator_build(record, start):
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
    ws = coordination._feature_record(root, slug, saved.start)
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
    if "unknown" in previous_critics:
        raise state.StateError(
            "a prior critic's family is unproved; no replacement was started"
        )
    runners = policy.runners_of(ws.state)
    harness = table.harness(selection["tool"]) if selection else None
    unavailable = bool(selection) and (
        reading.at_cutoff(selection["tool"], selection["model"])
        or selection["tool"] in runners.excluded
        or harness is None
        or not harness.supports(selection["model"], selection["effort"])
        or stage_selection.tool_provider(
            table, selection["tool"], selection["model"]
        )
        in previous_critics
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
        saved.save(ws.directory / coordination.STATE_FILE)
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
        or stage_selection.tool_provider(
            table, selection["tool"], selection["model"]
        )
        in previous_critics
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
        argv = coordination.codex_hook_argv(root, argv, coordination.CODEX_WORKER_HOOKS)
    elif chosen.tool == "antigravity":
        argv = coordination.antigravity_trust_argv(root, argv)
    prompt = (
        f"Use the adlc skill as the Lead Author of {slug}. First run "
        f"`./adlc lead resume {slug}`. Follow its derived action in this session "
        "through the selected lifecycle, with existing questions, approvals, and "
        "merge authority. Only you invoke lifecycle writes. Checkpoint before "
        "operator waits. Resume an open run; never abandon it on recovery. "
        "Do not open a coordinator or dispatch a stage author."
    )
    prompt_args = (
        ("--prompt-interactive", prompt) if chosen.tool == "antigravity" else (prompt,)
    )
    terminal = orca.terminal_create(
        coordination.launch_text(table, chosen, root=root, argv=(*argv, *prompt_args)),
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
    path = workspace.workspace_dir(root, slug) / coordination.STATE_FILE
    with coordination.allocation_lock(root), coordination.coordination_lock(path):
        saved = coordination.DriverState.load(path, slug, str(root))
        return start_terminal(
            root, slug, orca=orca, saved=saved, replace=True, replace_model=model
        )


def status(root: Path, slug: str) -> dict[str, Any]:
    ws = state.load(root, slug)
    if not enabled(ws.state):
        return {"execution_mode": "coordinator"}
    return {"execution_mode": "lead", **ws.state["lead"], "next": pending(ws)}


def publish_notes(root: Path, slug: str, *, orca: Any = None) -> dict[str, Any]:
    """Publish pending post-close observations for a Lead feature to Linear."""
    from adlc import linear

    ws = state.load(root, slug)
    if not enabled(ws.state):
        raise state.StateError(
            "this feature is not in Lead mode",
            f"use `./adlc orca after-wake {slug} --json` for coordinator features",
        )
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
        for key in keys - {"run_seqs", "phase_ids"}:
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
            identity(row, identity_keys | {"run_seqs", "phase_ids"}, "lead.sessions")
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
    if not isinstance(child, dict) or set(child) != keys:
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
    ):
        found.append("Lead child role or status is invalid")
    for key in ("files", "result", "report"):
        paths = child[key] if key == "files" else [child[key]]
        if not isinstance(paths, list) or any(
            not isinstance(p, str)
            or (p and (Path(p).is_absolute() or ".." in Path(p).parts))
            for p in paths
        ):
            found.append(f"Lead child {key} must name repository-relative paths")
    if not isinstance(child["selection"], dict) or set(child["selection"]) != {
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
    if observed and observed[1] != process["pid_started"]:
        return "unresolved"
    if observed:
        return "running"
    group = critic_process.group_runs(process["pid"])
    if group is not False:
        return "running" if group else "unresolved"
    runner = processes.get(process["runner_pid"])
    if runner and runner[1] != process["runner_started"]:
        return "unresolved"
    if (
        runner
        and process["runner_pid"] != os.getpid()
        and not (ws.root / child["result"]).is_file()
    ):
        return "running"
    for item in runtime.get("writer_children", []):
        observed = processes.get(item["pid"])
        if observed and observed[1] != item["started"]:
            return "unresolved"
        if observed and not worker_observation._harness_service(observed[2]):
            return "running"
    try:
        code = int(log.with_suffix(".exit").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unresolved"
    return "completed" if code == 0 else "failed"


def input_files(ws: state.Workspace, *, result: str = "") -> dict[str, str]:
    listed = coordination._git(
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
        found[name] = hashlib.sha256(str(mode).encode() + b"\0" + value).hexdigest()
    return found


def file_digest(value: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def active_assignments(root: Path) -> list[tuple[str, str]]:
    """Use existing local records as reservations; keep uncertain starts active."""
    found = []
    processes = worker_observation._processes()
    listed = coordination._git(root, "worktree", "list", "--porcelain")
    roots = [
        Path(line.removeprefix("worktree "))
        for line in listed.stdout.splitlines()
        if line.startswith("worktree ")
    ]
    for checkout in roots or [root]:
        parent = workspace.features_dir(checkout)
        parent = checkout / parent
        if not parent.is_dir():
            continue
        for directory in parent.iterdir():
            if not directory.is_dir() or directory.name == "archive":
                continue
            driver = coordination.DriverState.load(
                directory / coordination.STATE_FILE, directory.name, str(checkout)
            )
            assignment = driver.assignment
            latest = (driver.coordinator.get("sessions") or [{}])[-1]
            exited = (
                processes is not None
                and latest.get("pid")
                and latest["pid"] not in processes
            )
            delivered = (
                assignment and assignment.delivery_result.get("status") == "delivered"
            )
            if (
                latest.get("tool")
                and not latest.get("closed")
                and not exited
                and not delivered
            ):
                found.append((latest["tool"], latest["model"]))
            if assignment and not assignment.accepted:
                found.append((assignment.tool, assignment.model))
            elif not assignment and driver.usage_limit_switch.get(
                "replacement_selection"
            ):
                choice = driver.usage_limit_switch["replacement_selection"]
                found.append((choice["tool"], choice["model"]))
            pending_ws = state.Workspace(
                checkout, directory.name, directory / workspace.STATE_FILE, {}
            )
            if not (directory / LOCAL_FILE).is_file() and not control_path(pending_ws).is_file():
                continue
            if not (directory / workspace.STATE_FILE).is_file():
                runtime = local(pending_ws)
                choice = runtime.get("reservation") or driver.start.get("lead")
                if choice:
                    found.append((choice["tool"], choice["model"]))
                continue
            ws = state.load(checkout, directory.name)
            local(ws)
            if not enabled(ws.state):
                continue
            if release_state(ws) != "exited":
                owner = ws.state["lead"]["owner"]
                found.append((owner["tool"], owner["model"]))
            for child in ws.state["lead"]["children"]:
                if child["status"] != "accepted" and child_state(ws, child) in (
                    "running",
                    "unresolved",
                ):
                    found.append(
                        (child["selection"]["tool"], child["selection"]["model"])
                    )
    return found


def ensure_children_reconciled(ws: state.Workspace) -> None:
    if any(c["status"] != "accepted" for c in ws.state["lead"]["children"]):
        raise state.StateError(
            "the prior child must be collected and accepted before new work"
        )


def launch_child(
    root: Path, slug: str, *, role: str, prompt: str = "", files: tuple[str, ...] = ()
) -> dict[str, Any]:
    from adlc import brief, control, linear, verify

    linear.refuse_secret_shaped(prompt, "--prompt")
    path = workspace.workspace_dir(root, slug) / coordination.STATE_FILE
    # A critic needs Lead-owned verification in its own run before dispatch.
    with coordination.allocation_lock(root), coordination.coordination_lock(path):
        ws = state.load(root, slug)
        require_writer(ws)
        ensure_children_reconciled(ws)
        run = lifecycle.open_run(ws.state)
        table = policy.load(root)
        profile = validate_preferences(root)
        reading = quota.with_active(root, quota.read())
        if role == "critic":
            stage = (
                run["stage"]
                if run
                else control._effective_next_stage(ws).stage
            )
            if stage not in workflow_rules.CRITIC_STAGES:
                raise state.StateError("no critic is due for this feature")
            target = brief.resolve_target(ws, stage, "")
            extra_producers = coordination.delivery_repair_producers(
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
                or not chosen.independent
                or reading.at_cutoff(chosen.tool, chosen.model)
            ):
                raise state.StateError(
                    "no independent critic is eligible under the current policy and quota"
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
                verification_runs.append(checked_cases.seq)
    with coordination.allocation_lock(root), coordination.coordination_lock(path):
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
            saved = coordination.DriverState.load(path, slug, str(root))
            choices = [
                stage_selection.Selection(
                    stage=stage, stage_class="build", reason="sequential coding", **c
                )
                for c in role_candidates(
                    root,
                    selection_view(ws.state, saved.start),
                    "delegate",
                    reading,
                    stage=stage,
                )
            ]
            eligible_choices = []
            for candidate in choices:
                view = json.loads(json.dumps(ws.state))
                owner = {
                    "tool": candidate.tool,
                    "provider": stage_selection.tool_provider(
                        table, candidate.tool, candidate.model
                    ),
                    "model": candidate.model,
                    "run_seqs": [run["seq"]],
                    "phase_ids": list(phases),
                }
                view["lead"]["sessions"].append(owner)
                future = stage_selection.select_stage(
                    table,
                    view,
                    "code-review",
                    phases=phases,
                    reading=reading,
                    review_preference=profile.get("critic"),
                )
                if (
                    future
                    and future.independent
                    and not reading.at_cutoff(future.tool, future.model)
                ):
                    eligible_choices.append(candidate)
            ordered = reading.order(
                ((c.tool, c.model) for c in eligible_choices),
                preferred=profile.get("delegate", {}).get("tool", ""),
            )
            chosen = next((c for c in eligible_choices if (c.tool, c.model) == ordered[0]), None) if ordered else None
            if chosen is None:
                return {
                    "action": "author-directly",
                    "reason": "optional delegation leaves no eligible independent critic",
                }
        else:
            target = brief.resolve_target(ws, stage, "")
            extra_producers = coordination.delivery_repair_producers(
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
                or not chosen.independent
                or reading.at_cutoff(chosen.tool, chosen.model)
            ):
                raise state.StateError("no independent critic is eligible")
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
        if role == "critic":
            child["files"] = [report]
            if stage == "plan-security-review":
                child["files"].append(f"{ws.prefix}/threat-model.md")
        if role == "critic":
            rendered = brief.render(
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
                completion="Return the report to the Lead; run no lifecycle transition.",
            )
            prompt = (
                rendered
                + "\nRead the named review guide and template. Write only the assigned report "
                f"at {report}. The Lead owns lifecycle transactions. Return observations in the report; "
                "run no ADLC command, edit no product file, and make no commit. Use the Lead's recorded verification evidence."
                + (
                    f" Also write the assigned threat model at {ws.prefix}/threat-model.md."
                    if stage == "plan-security-review"
                    else ""
                )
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
            argv = coordination.antigravity_trust_argv(root, argv)
        if not argv:
            raise state.StateError("the selected child has no headless command")
        runtime = local(ws)
        log = str(control_path(ws).parent / f".critic-{request}.log")
        runtime.setdefault("children", {})[request] = {
            "log": log,
            "prompt": prompt,
            "owner_id": ws.state["lead"]["owner"]["id"],
            "before": input_files(ws, result=result),
            "index": coordination._git(root, "diff", "--cached", "--binary").stdout,
            "writer_children": [],
        }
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
                runtime_identity.DRIVER_RUN,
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
        measured = collector.coordinator_usage(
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


def finalize_child(root: Path, slug: str, request: str) -> dict[str, Any]:
    """The exited supervisor writes a request-bound result outside the record."""
    path = workspace.workspace_dir(root, slug) / coordination.STATE_FILE
    with coordination.coordination_lock(path):
        ws = state.load(root, slug)
        child = child_for(ws, request)
        result = root / child["result"]
        if result.is_file():
            return json.loads(result.read_text(encoding="utf-8"))
        return _finalize_child(root, slug, request)


def _finalize_child(root: Path, slug: str, request: str) -> dict[str, Any]:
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
    measured = measured_child(ws, child)
    report = root / child["report"] if child["report"] else None
    text = report.read_text(encoding="utf-8") if report and report.is_file() else ""
    verdict = (
        documents.listed_value(
            " ".join(documents.review_sections(text).get("Verdict", [])),
            (
                "approve",
                "approve with changes",
                "reject",
                "ship",
                "ship with fixes",
                "do not ship",
                "security-approved",
                "must-fix",
                "do-not-ship",
                "rework required",
            ),
        )
        if text
        else ""
    )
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
        "report_digest": hashlib.sha256(text.encode()).hexdigest() if text else "",
        "verdict": verdict,
        "ended": state.now(),
    }
    workspace.write_text_atomically(
        root / child["result"], json.dumps(value, indent=2) + "\n"
    )
    return value


def child_command(root: Path, slug: str, request: str, action: str) -> dict[str, Any]:
    from adlc import control

    path = workspace.workspace_dir(root, slug) / coordination.STATE_FILE
    with coordination.coordination_lock(path):
        ws = state.load(root, slug)
        require_writer(ws)
        child = child_for(ws, request)
        runtime = local(ws)
        native = runtime.get("children", {}).get(request)
        if native:
            process = critic_process.identity(
                (root / native["log"]).with_suffix(".process.json"),
                native["owner_id"],
                request,
            )
            processes = worker_observation._processes()
            if process and processes is not None:
                writer = coordination.Assignment(
                    stage=child["stage"],
                    pid=process["pid"],
                    pid_started=process["pid_started"],
                    writer_children=native.get("writer_children", []),
                )
                worker_observation.remember_children(writer, processes)
                native["writer_children"] = writer.writer_children
                save_local(ws, runtime)
        if child["accepted"] is not None:
            if (
                hashlib.sha256((root / child["result"]).read_bytes()).hexdigest()
                != child["accepted"]["result_digest"]
            ):
                raise state.StateError("the accepted child artifact changed")
            return {"request_id": request, "accepted": child["accepted"]}
        condition = child_state(ws, child)
        if action == "wait" or condition not in ("completed", "failed"):
            return {"request_id": request, "state": condition}
        result_path = root / child["result"]
        result = (
            json.loads(result_path.read_text(encoding="utf-8"))
            if result_path.is_file()
            else finalize_child(root, slug, request)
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
        removed = (
            child["role"] == "delegate"
            and bool(result["changed_paths"])
            and current_files == runtime["before"]
        )
        if state.head(root) != child["input_sha"] or (
            file_digest(current_files) != result.get("output_fingerprint")
            and not removed
        ):
            raise state.StateError(
                "the child output changed before collection or acceptance"
            )
        runtime = local(ws)["children"][request]
        if (
            coordination._git(root, "diff", "--cached", "--binary").stdout
            != runtime["index"]
        ):
            raise state.StateError("the child changed the Git index")
        for name in result["changed_paths"]:
            allowed = child["files"] or (
                [child["report"]] if child["role"] == "critic" else []
            )
            if (
                not removed
                and allowed
                and not any(
                    name == p or name.startswith(p.rstrip("/") + "/") for p in allowed
                )
            ):
                raise state.StateError(
                    "the child changed a path outside its assigned scope"
                )
        measured = measured_child(ws, child)
        if (
            result["identity"] != measured["identity"]
            or result["usage"] != measured["usage"]
            or result["session_digest"]
            != collector.session_digest(child["selection"]["tool"], measured["session"])
        ):
            raise state.StateError(
                "the saved child result disagrees with its measured session"
            )
        changed = sorted(
            name
            for name in runtime["before"].keys() | current_files.keys()
            if runtime["before"].get(name) != current_files.get(name)
        )
        report = root / child["report"] if child["report"] else None
        report_text = (
            report.read_text(encoding="utf-8") if report and report.is_file() else ""
        )
        report_digest = (
            hashlib.sha256(report_text.encode()).hexdigest() if report_text else ""
        )
        if (
            (not removed and result["changed_paths"] != changed)
            or result["report_digest"] != report_digest
            or result["completion"] != condition
        ):
            raise state.StateError(
                "the result does not match its observed output and exit"
            )
        identity = measured["identity"]
        contributed = (
            child["role"] == "delegate"
            and bool(result["changed_paths"])
            and not removed
        )
        if (identity["provider"] == "unknown" or identity["model"] == "unknown") and (
            contributed or child["role"] == "critic"
        ):
            raise state.StateError("the actual child producer identity is unknown")
        if action == "collect":
            return result
        entry_seq = None
        rollback_report: tuple[Path, bytes, int] | None = None
        rollback_result: tuple[Path, bytes, int] | None = None
        try:
            if child["role"] == "critic":
                if condition != "completed" or result["completion"] != "completed":
                    raise state.StateError(
                        "a failed critic cannot supply a completed review"
                    )
                report_path = root / child["report"]
                original_report_bytes = (
                    report_path.read_bytes() if report_path.is_file() else b""
                )
                original_report_mode = (
                    stat.S_IMODE(report_path.lstat().st_mode)
                    if report_path.is_file()
                    else 0o644
                )
                original_result_bytes = result_path.read_bytes()
                original_result_mode = stat.S_IMODE(result_path.lstat().st_mode)
                original_report = original_report_bytes.decode("utf-8")
                normalized_report = _normalize_headless_critic_report(
                    ws, original_report
                )
                rewrote_report = normalized_report != original_report
                if rewrote_report:
                    rollback_report = (
                        report_path,
                        original_report_bytes,
                        original_report_mode,
                    )
                    install._atomic_write_bytes(
                        report_path,
                        normalized_report.encode("utf-8"),
                        mode=original_report_mode,
                    )
                promotion = _planned_verdict_promotion(ws, child, result)
                effective_verdict = promotion[0] if promotion else result["verdict"]
                check_review_evidence(ws, child, effective_verdict)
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
                    extra_producers=coordination.delivery_repair_producers(
                        ws, table, stage=child["stage"]
                    ),
                )
                if verdict.same_provider_as_producer or verdict.producer_unproved:
                    raise state.StateError("the actual critic shares a producer family")
                final_report = promotion[1] if promotion else normalized_report
                updated_report = rewrote_report or bool(promotion)
                promoted_result = result
                if updated_report:
                    rollback_report = (
                        report_path,
                        original_report_bytes,
                        original_report_mode,
                    )
                    rollback_result = (
                        result_path,
                        original_result_bytes,
                        original_result_mode,
                    )
                    report_bytes = final_report.encode("utf-8")
                    install._atomic_write_bytes(
                        report_path, report_bytes, mode=original_report_mode
                    )
                    report_digest = hashlib.sha256(
                        report_path.read_text(encoding="utf-8").encode()
                    ).hexdigest()
                    report_mode = report_path.lstat().st_mode
                    report_entry_digest = hashlib.sha256(
                        str(report_mode).encode() + b"\0" + report_bytes
                    ).hexdigest()
                    promoted_files = {
                        **current_files,
                        child["report"]: report_entry_digest,
                    }
                    promoted_result = {
                        **result,
                        "verdict": effective_verdict,
                        "report_digest": report_digest,
                        "output_fingerprint": file_digest(promoted_files),
                    }
                    install._atomic_write_bytes(
                        result_path,
                        (json.dumps(promoted_result, indent=2) + "\n").encode("utf-8"),
                        mode=original_result_mode,
                    )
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
                        notes="Imported the bound child review.",
                        phases=tuple(child["phases"]),
                        review=child["report"],
                        declared={"threat_model": f"{ws.prefix}/threat-model.md"}
                        if child["stage"] == "plan-security-review"
                        else None,
                    )
                finally:
                    _accepting.reset(token)
                if updated_report:
                    result = promoted_result
                entry_seq = ws.state["history"][-1]["seq"]
            usage_ref = (
                session_usage_ref(identity["tool"], result["session_digest"])
                if result["session_digest"]
                else f"child-{request}"
            )
            store_session_usage(
                ws,
                ref=usage_ref,
                tool=identity["tool"],
                session=measured["session"],
                usage=measured["usage"],
                started=child["started"],
                ended=result["ended"],
                effort=identity["effort"],
            )
            child["status"] = "accepted"
            child["accepted"] = {
                "result_digest": hashlib.sha256(result_path.read_bytes()).hexdigest(),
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
        except BaseException:
            if rollback_report is not None:
                install._atomic_write_bytes(
                    rollback_report[0], rollback_report[1], mode=rollback_report[2]
                )
            if rollback_result is not None:
                install._atomic_write_bytes(
                    rollback_result[0], rollback_result[1], mode=rollback_result[2]
                )
            raise
        return {"request_id": request, "accepted": child["accepted"]}


_BLOCKING_VERDICT = {
    "spec-review": "reject",
    "plan-review": "reject",
    "code-review": "do not ship",
    "plan-security-review": "rework required",
    "code-security-review": "must-fix",
}
_SIMPLICITY_VERDICT = {
    "approve": "approve with changes",
    "ship": "ship with fixes",
}
_BLOCKING_VERDICT_PROBLEMS = frozenset(
    {
        "a required security action requires a blocking verdict",
        "a failed required-result closure requires a blocking verdict",
    }
)
_SIMPLICITY_VERDICT_PROBLEM = "failed simplicity prevents approve or ship"


_FINDING_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_/.])([FSK]\d+)(?![A-Za-z0-9_/]|\.[A-Za-z0-9_])"
)
_REQUEST_SUMMARY_RE = re.compile(
    r"^(\s*(?:-\s*)?(?:Defects|Can be removed):\s*)"
    r"([FSK]\d+(?:\s*(?:,|–|-|to|and)\s*[FSK]\d+)*)"
    r"(?=$|[\s.;,):—-])",
    re.I,
)


def _replace_simplicity_pass_with_fail(text: str) -> str | None:
    """Promote `Result: pass` to `Result: fail` on the first non-empty line under
    the single `## Simplicity result` heading outside code fences."""
    lines = text.splitlines(keepends=True)
    unmasked = documents._outside_fences(text)
    in_simplicity = False
    headings = 0
    target_index: int | None = None
    pattern = re.compile(r"^([\s*_`]*Result:\s*[*_`]*)(pass)(?![A-Za-z0-9-])", re.I)
    for index, visible in enumerate(unmasked):
        stripped = visible.strip()
        if stripped.startswith("## "):
            in_simplicity = stripped[3:].strip() == documents.SIMPLICITY_SECTION
            if in_simplicity:
                headings += 1
            continue
        if in_simplicity and target_index is None and stripped:
            target_index = index
    if headings != 1 or target_index is None:
        return None
    replaced, count = pattern.subn(r"\1fail", lines[target_index], count=1)
    if count != 1:
        return None
    lines[target_index] = replaced
    return "".join(lines)


def _normalize_headless_critic_report(ws: state.Workspace, text: str) -> str:
    """Apply strictly mechanical, non-substantive fixes to a verified unedited
    headless critic report:
    1. Continue out-of-order contiguous finding IDs (e.g. restarted F1/K1) from
       the feature's next unused ID when both source and destination IDs are
       disjoint from earlier finding checks and protected sections, rewriting
       only finding headings and structured Request check summary lines outside
       code fences so evidence and prose stay untouched.
    2. Promote `Simplicity result` `Result: pass` to `Result: fail` when the
       report names a simplicity (`K`) finding (never weakens `fail` to `pass`).
    """
    if not text:
        return text
    updated = text
    findings = documents.read_findings(updated)
    previous = documents.previous_findings(ws.state)
    sections = documents.review_sections(updated)
    protected_ids = {row[0] for row in documents.closure_rows(updated)}
    for heading in ("Review context", "Confirmed finding decisions"):
        for line in sections.get(heading, []):
            protected_ids.update(_FINDING_TOKEN_RE.findall(line))
    mapping: dict[str, str] = {}
    for letter in lifecycle.FINDING_LETTERS:
        nums = [int(f.id[1:]) for f in findings if f.id[0] == letter]
        expected = previous.get(letter, 0) + 1
        old_ids = {f"{letter}{n}" for n in nums}
        new_ids = {f"{letter}{expected + idx}" for idx in range(len(nums))}
        if (
            nums
            and nums[0] < expected
            and nums == list(range(nums[0], nums[0] + len(nums)))
            and old_ids.isdisjoint(protected_ids)
            and new_ids.isdisjoint(protected_ids)
        ):
            for idx, old_num in enumerate(nums):
                mapping[f"{letter}{old_num}"] = f"{letter}{expected + idx}"
    if mapping:
        lines = updated.splitlines(keepends=True)
        unmasked = documents._outside_fences(updated)
        out_lines: list[str] = []
        section = ""
        for line, visible in zip(lines, unmasked, strict=True):
            stripped = visible.strip()
            if stripped.startswith("## "):
                section = stripped[3:].strip()
                out_lines.append(line)
                continue
            heading_match = documents._FINDING_HEADING.match(visible) if visible else None
            if heading_match:
                old_id = heading_match.group(1)
                new_id = mapping.get(old_id, old_id)
                out_lines.append(
                    line[: heading_match.start(1)]
                    + new_id
                    + line[heading_match.end(1) :]
                )
            elif visible and section == documents.REQUEST_CHECK:
                summary_match = _REQUEST_SUMMARY_RE.match(visible)
                if summary_match:
                    span_start, span_end = summary_match.span(2)
                    replaced_ids = _FINDING_TOKEN_RE.sub(
                        lambda m: mapping.get(m.group(1), m.group(1)),
                        line[span_start:span_end],
                    )
                    out_lines.append(
                        line[:span_start] + replaced_ids + line[span_end:]
                    )
                else:
                    out_lines.append(line)
            else:
                out_lines.append(line)
        candidate = "".join(out_lines)
        expected_ids = [mapping.get(f.id, f.id) for f in findings]
        if [f.id for f in documents.read_findings(candidate)] == expected_ids:
            updated = candidate
    post_findings = documents.read_findings(updated)
    if (
        documents.simplicity_named(updated, post_findings)
        and documents.listed_value(
            documents._stated_result(updated) or "", lifecycle.SIMPLICITY_RESULTS
        )
        == "pass"
    ):
        promoted_simplicity = _replace_simplicity_pass_with_fail(updated)
        if promoted_simplicity is not None:
            updated = promoted_simplicity
    return updated


def _replace_report_verdict(text: str, old: str, new: str) -> str | None:
    """Replace the verdict token on the first non-empty line under the single
    `## Verdict` heading outside code fences."""
    lines = text.splitlines(keepends=True)
    unmasked = documents._outside_fences(text)
    in_verdict = False
    verdict_headings = 0
    target_index: int | None = None
    pattern = re.compile(
        rf"^([\s*_`]*){re.escape(old)}(?![A-Za-z0-9-])",
        re.IGNORECASE,
    )
    for index, visible in enumerate(unmasked):
        stripped = visible.strip()
        if stripped.startswith("## "):
            in_verdict = stripped[3:].strip() == "Verdict"
            if in_verdict:
                verdict_headings += 1
            continue
        if in_verdict and target_index is None and stripped:
            target_index = index
    if verdict_headings != 1 or target_index is None:
        return None
    replaced, count = pattern.subn(rf"\1{new}", lines[target_index], count=1)
    if count != 1:
        return None
    lines[target_index] = replaced
    return "".join(lines)


def _planned_verdict_promotion(
    ws: state.Workspace,
    child: dict[str, Any],
    result: dict[str, Any],
) -> tuple[str, str] | None:
    """Return `(promoted_verdict, updated_report)` when an understated
    headless critic verdict is the only closure refusal, else None.

    A headless Lead critic cannot run `./adlc finish` to see and correct a
    verdict-strength refusal, and editing the report manually breaks the
    child's saved output fingerprint. Promoting only toward a stricter
    verdict after verifying the unedited report preserves every finding
    while breaking that deadlock."""
    current = str(result.get("verdict") or "")
    prefix = f"{child['report']}: "
    problems = [
        item.removeprefix(prefix)
        for item in documents.review_closure_problems(
            ws.root,
            child["report"],
            ws.state,
            child["stage"],
            tuple(child["phases"]),
            current,
        )
    ]
    if not problems or not set(problems) <= (
        _BLOCKING_VERDICT_PROBLEMS | {_SIMPLICITY_VERDICT_PROBLEM}
    ):
        return None
    promoted = (
        _BLOCKING_VERDICT.get(child["stage"], "")
        if set(problems) & _BLOCKING_VERDICT_PROBLEMS
        else _SIMPLICITY_VERDICT.get(current, "")
    )
    if not promoted or promoted == current:
        return None
    report_path = ws.root / child["report"]
    if not report_path.is_file():
        return None
    updated = _replace_report_verdict(
        report_path.read_bytes().decode("utf-8"), current, promoted
    )
    return (promoted, updated) if updated is not None else None


def check_review_evidence(
    ws: state.Workspace, child: dict[str, Any], verdict: str
) -> None:
    from adlc import verify

    runs, _ = verify._load_records(verify._records_path(ws.root, ws.slug))
    selected = [
        next((run for run in runs if run.get("seq") == seq), None)
        for seq in child["verification_runs"]
    ]
    if not selected or any(
        run is None
        or (run.get("scope") != "static" and run.get("stage") != child["stage"])
        for run in selected
    ):
        raise state.StateError("the critic has no bound Lead verification evidence")
    if verdict in (
        "approve",
        "approve with changes",
        "ship",
        "ship with fixes",
        "security-approved",
    ):
        open_code_reviews = [
            entry
            for entry in workflow_rules.open_reviews(ws.state)
            if entry.get("stage") == "code-review"
        ]
        open_code_phases = {
            phase
            for entry in open_code_reviews
            for phase in (entry.get("phases") or ())
        }
        has_unphased_code_review = any(
            not entry.get("phases") for entry in open_code_reviews
        )
        phases_covered = (
            has_unphased_code_review
            if not child["phases"]
            else has_unphased_code_review or set(child["phases"]) <= open_code_phases
        )
        # In all-reviews, code-security-review runs before resolve on the same
        # product tree whose failing tests an open code-review already cited; a
        # security review with no `act` finding cannot return a blocking
        # security verdict, so those already-cited failures do not block
        # `security-approved` while the sibling code-review remains open.
        cited_failed_runs = (
            verify.missing_evidence_requirements(
                ws,
                [
                    str(entry["review"])
                    for entry in open_code_reviews
                    if entry.get("review")
                ],
                runs,
            )
            if (
                child["stage"] == "code-security-review"
                and verdict == "security-approved"
                and phases_covered
            )
            else []
        )
        cited_trees = {
            str(r.get("tree_after") or "")
            for r in cited_failed_runs
            if r.get("tree_after")
        }
        cited_failed_tests = {
            test
            for r in cited_failed_runs
            for check in r.get("checks") or ()
            for test in check.get("failed_tests") or ()
        }

        def _covered_by_open_code_review(run: dict[str, Any]) -> bool:
            if (
                not cited_failed_runs
                or run.get("scope") == "static"
                or run.get("required_selection_complete") is not True
                or run.get("result") != "failed"
            ):
                return False
            run_tree = str(run.get("tree_after") or "")
            if not run_tree or run_tree not in cited_trees:
                return False
            run_failed = {
                test
                for check in run.get("checks") or ()
                for test in check.get("failed_tests") or ()
            }
            return bool(run_failed) and run_failed <= cited_failed_tests

        def _run_passes(candidate: dict[str, Any]) -> bool:
            if candidate.get("scope") == "static":
                return candidate.get("passed") is True
            return (
                candidate.get("required_selection_complete") is True
                and candidate.get("result") == "passed"
            )

        def _superseded_by_passing_run(run: dict[str, Any]) -> bool:
            run_seq = run.get("seq")
            run_head = str(run.get("head") or "")
            run_tree = str(run.get("tree_after") or "")
            if (
                type(run_seq) is not int
                or not run_head
                or not run_tree
                or run_tree == "unknown"
                or run_head != child.get("input_sha")
                or str(run.get("tree_before") or "") != run_tree
            ):
                return False
            is_static = run.get("scope") == "static"
            if not is_static and (
                run.get("required_selection_complete") is not True
                or run.get("result") != "failed"
            ):
                return False
            run_base = str(run.get("selection_base") or "")
            if not is_static and (not run_base or run_base == "unresolved"):
                return False
            later_same_tree = [
                later
                for later in runs
                if type(later.get("seq")) is int
                and later["seq"] > run_seq
                and later.get("scope") == run.get("scope")
                and later.get("stage") == run.get("stage")
                and str(later.get("head") or "") == run_head
                and str(later.get("tree_before") or "") == run_tree
                and str(later.get("tree_after") or "") == run_tree
                and (
                    is_static
                    or (
                        str(later.get("selection_base") or "") == run_base
                        and later.get("selector") == run.get("selector")
                        and later.get("feature_reader_modules")
                        == run.get("feature_reader_modules")
                        and (later.get("keyword") or None)
                        == (run.get("keyword") or None)
                        and (later.get("marker") or None)
                        == (run.get("marker") or None)
                    )
                )
            ]
            if not later_same_tree:
                return False
            latest = max(later_same_tree, key=lambda item: item["seq"])
            if not _run_passes(latest):
                return False
            return is_static or verify.has_complete_suite_results(
                latest.get("suites") or {}, root=ws.root
            )

        if any(
            not _run_passes(run)
            and not _covered_by_open_code_review(run)
            and not _superseded_by_passing_run(run)
            for run in selected
        ):
            raise state.StateError(
                "failed or incomplete required evidence cannot become a successful review"
            )


def reviewed_families(ws: state.Workspace) -> set[str]:
    families = {
        entry.get("provider") or "unknown"
        for entry in ws.state.get("history") or []
        if str(entry.get("stage") or "").endswith("review")
    }
    for child in (ws.state.get("lead") or {}).get("children", []):
        if child["role"] == "critic" and child_state(ws, child) in (
            "completed",
            "failed",
        ):
            families.add(measured_child(ws, child)["identity"]["provider"])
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
    measured = collector.coordinator_usage(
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
    if usage:
        if previous and previous.get("usage"):
            for key in execution.USAGE_MEASURES:
                old, new = previous["usage"].get(key), usage.get(key)
                if old is not None and (new is None or new < old):
                    raise state.StateError(
                        "the session counter does not extend the accepted measurement"
                    )
            started = min(started, previous["started"])
        collector.append_coordinator_row(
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
