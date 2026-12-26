"""`./adlc orca start`: the worktree, the saved request, and the first Lead terminal."""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

import yaml

from adlc import (
    branch_commits,
    config,
    delivery_hold,
    documents,
    driver_state,
    linear,
    observations,
    orca_cli,
    policy,
    state,
    stops,
    timeline,
    workspace,
)
from adlc.state import StateError, Workspace

#: Startup-call retries pause through a transient runtime outage.
ORCA_RETRY_ATTEMPTS = 3
ORCA_RETRY_PAUSE_SECONDS = 30.0
#: How long `orca start` waits for a new worktree's setup script to give
#: `./adlc` its environment, and the pause between two checks: `worktree
#: create` returns before the script runs, and a cold package cache is slow.
SETUP_WAIT_SECONDS = 600.0
SETUP_PAUSE_SECONDS = 2.0
#: The title of the terminal Orca runs a new worktree's setup script in, and
#: the script it types there.
SETUP_TITLE = "Setup"
SETUP_RUNNER = "orca/setup-runner.sh"


def retry_orca[T](
    operation: Callable[[], T],
    *,
    label: str,
    say: Callable[[str], None],
    sleep: Callable[[float], None],
    failed: Callable[[], None] = lambda: None,
) -> T:
    """Retry one recoverable operation, preserving its saved resource identity.

    `failed` runs on every failed attempt, the last included, so the caller
    records each retry observation before the error leaves this function.
    """
    for attempt in range(ORCA_RETRY_ATTEMPTS):
        try:
            return operation()
        except orca_cli.OrcaError as error:
            failed()
            if attempt + 1 == ORCA_RETRY_ATTEMPTS:
                raise
            say(
                f"{label} failed ({error}); the same operation resumes in "
                f"{int(ORCA_RETRY_PAUSE_SECONDS)} seconds"
            )
            sleep(ORCA_RETRY_PAUSE_SECONDS)
    raise AssertionError("the retry loop returned no result")


def _note_retry(path: Path, slug: str, worktree: str) -> None:
    """Record one retry observation in the saved state on disk, under its lock."""
    with driver_state.coordination_lock(path):
        saved = driver_state.DriverState.load(path, slug, worktree)
        driver_state.record_observation(saved, "retry", state.now())
        saved.save(path)


class _MissingRequest(StateError):
    """A first start without its request; its next action names the options,
    which the start's other refusals do not repeat."""


class _OpenBlockers(StateError):
    """A first start whose issue a not-done issue blocks; its next action is
    the operator's answer, which the start's other refusals do not name."""

    def __init__(self, message: str, next_action: str) -> None:
        super().__init__(message, next_action, "stop-or-resume")


def _open_blockers(
    orca: Any,
    issue: str,
    *,
    root: Path | None = None,
    feature: str | dict[str, Any] | None = None,
    despite_blockers: bool = False,
) -> list[str]:
    """The issues that block `issue` and that Linear states neither done nor
    canceled, each as `<KEY> (<state type>)`.

    Only a related issue's key and its state type are read, because titles
    and descriptions are issue text; a key outside the Linear grammar reaches
    no command and counts as an open blocker.
    """
    relations = orca.linear("issue", "--id", issue, "--relations").get("relations")
    keys = sorted(
        {
            str((relation.get("relatedIssue") or {}).get("identifier") or "")
            for relation in relations or []
            if isinstance(relation, dict)
            and relation.get("type") == "blocks"
            and relation.get("direction") == "inbound"
        }
    )
    blockers: list[str] = []
    origin_cache: dict[str, Any] = {}
    for key in keys:
        if not re.fullmatch(documents.ISSUE_KEY, key):
            blockers.append("an issue whose key is not a Linear key")
            continue
        read = orca.linear("issue", "--id", key, "--comments")
        found = read.get("issue") or {}
        kind = str((found.get("state") or {}).get("type") or "unknown")
        if kind == "completed" and root is not None:
            problem = _completion_dependency(
                root, key, read, feature=feature, origin_cache=origin_cache
            )
            if problem:
                raise StateError(
                    f"{key}: {problem}",
                    "deliver or promote the blocker commit to the dependent target, then retry",
                )
        elif kind != "canceled" and not despite_blockers:
            blockers.append(f"{key} ({kind})")
    return blockers


def _completion_dependency(
    root: Path,
    issue: str,
    read: dict[str, Any],
    *,
    feature: str | dict[str, Any] | None = None,
    origin_cache: dict[str, Any] | None = None,
) -> str:
    """A completed same-repository blocker must reach the dependent target."""
    completions = linear.completion_data(read)
    if not completions:
        return ""
    try:
        cache = origin_cache if origin_cache is not None else {}
        if not cache.get("fetched"):
            fetched = branch_commits._retry_locked(
                lambda: branch_commits._git(
                    root,
                    "fetch",
                    "--quiet",
                    "--no-tags",
                    "origin",
                    "+refs/heads/*:refs/remotes/origin/*",
                )
            )
            if fetched.returncode:
                return "origin history could not be fetched for the completion proof"
            refs = branch_commits._git(
                root, "for-each-ref", "--format=%(objectname)", "refs/remotes/origin/"
            )
            if refs.returncode:
                return "origin histories could not be listed for repository ownership"
            cache["fetched"] = True
            cache["revisions"] = list(dict.fromkeys(refs.stdout.split()))

        features_dir = workspace.features_dir(root).as_posix()
        needle = f"/issue/{issue}"
        records: list[Any] = []
        resolved_commits: dict[str, str] = {}
        for row in completions:
            if row.commit and row.commit not in resolved_commits:
                resolved = branch_commits._git(
                    root, "rev-parse", "--verify", f"{row.commit}^{{commit}}"
                )
                if not resolved.returncode:
                    resolved_commits[row.commit] = resolved.stdout.strip()

        # Fast path: check each named slug directly in the local checkout and in
        # its completion commit before scanning every remote branch.
        for row in completions:
            if not row.slug or workspace.slug_problems(row.slug):
                continue
            rel = f"{features_dir}/{row.slug}/adlc.yml"
            local_file = root / rel
            if local_file.is_file() and not local_file.is_symlink():
                text = local_file.read_text(encoding="utf-8")
                if needle in text:
                    records.append(yaml.safe_load(text))
            commit_sha = resolved_commits.get(row.commit)
            if commit_sha:
                shown = branch_commits._git(root, "show", f"{commit_sha}:{rel}")
                if not shown.returncode and needle in shown.stdout:
                    records.append(yaml.safe_load(shown.stdout))

        def _owned_matching() -> tuple[list[dict[str, Any]], list[Any]]:
            found_owned = [
                record
                for record in records
                if isinstance(record, dict)
                and linear.identifier_of(str(record.get("task") or "")) == issue
            ]
            found_matching = [
                row
                for row in completions
                if any(record.get("slug") == row.slug for record in found_owned)
            ]
            return found_owned, found_matching

        owned, matching = _owned_matching()
        fast_resolved = (len(completions) == 1 and len(matching) == 1) or len(
            matching
        ) > 1
        if not fast_resolved:
            for path in workspace.state_paths(root):
                text = path.read_text(encoding="utf-8")
                if needle in text:
                    records.append(yaml.safe_load(text))
            revisions = list(
                dict.fromkeys((*cache["revisions"], *resolved_commits.values()))
            )
            escaped_dir = re.sub(r"([*?\[\\])", r"\\\1", features_dir)
            pathspec = f":(glob){escaped_dir}/**/adlc.yml"
            for revision in revisions:
                listed = branch_commits._git(
                    root,
                    "grep",
                    "-l",
                    "-z",
                    "-F",
                    needle,
                    revision,
                    "--",
                    pathspec,
                )
                if listed.returncode not in (0, 1):
                    return "a repository history could not be read for blocker ownership"
                for entry in listed.stdout.split("\0"):
                    if not entry.endswith("/adlc.yml"):
                        continue
                    content = branch_commits._git(root, "show", entry)
                    if content.returncode:
                        return "a feature record could not be read for blocker ownership"
                    records.append(yaml.safe_load(content.stdout))
            owned, matching = _owned_matching()
        if not owned:
            return ""
        if len(matching) != 1:
            return "the same-repository completion identity is missing or ambiguous"
        row = matching[0]
        if row.problem:
            return row.problem
        # Only origin's fetched objects can establish this proof. A comment
        # cannot supply a remote, a command, or an operator override.
        commit_sha = resolved_commits.get(row.commit)
        if not commit_sha:
            resolved = branch_commits._git(root, "rev-parse", "--verify", f"{row.commit}^{{commit}}")
            if resolved.returncode:
                return "the required completion commit is missing or ambiguous"
            commit_sha = resolved.stdout.strip()
        target = workspace.selected_branch_head(root, feature)[1]
        if workspace.is_ancestor(root, commit_sha, target) is not True:
            return "the completion commit is not proved on the dependent target"
        return ""
    except (OSError, ValueError, yaml.YAMLError) as error:
        return f"the required completion proof could not be read: {error}"


def recent_builds(root: Path, slug: str, table: policy.Policy) -> dict[str, int]:
    """How often each build harness was chosen in the last ten other features,
    across active and frozen records."""
    records: list[tuple[datetime, str, dict[str, Any]]] = []
    for path in workspace.state_paths(root):
        record = timeline.load_state(path)
        name = str(record.get("slug") or path.parent.name)
        if name == slug:
            continue
        created = record.get("created")
        instant = (
            created
            if isinstance(created, datetime)
            else datetime.fromisoformat(str(created).replace("Z", "+00:00"))
        )
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=UTC)
        records.append((instant, name, record))
    counts = dict.fromkeys(table.build_harness, 0)
    for _, _, record in sorted(
        records, key=lambda item: (item[0], item[1]), reverse=True
    )[:10]:
        build = (record.get("runners") or {}).get("build")
        if not build:
            build = next(
                (
                    entry.get("tool")
                    for entry in record.get("history") or []
                    if isinstance(entry, dict)
                    and entry.get("stage") in (stops.SPECIFICATION, "scope")
                    and entry.get("tool")
                ),
                "",
            )
        if build in counts:
            counts[build] += 1
    return counts


def operator_build(record: dict[str, Any], start: Mapping[str, Any]) -> str:
    """The build harness the operator chose, while it is not excluded; "" for
    an automatic one.

    The record's build when the latest `runner override` decision that sets a
    build names it and the operator decided it; with no such decision (before
    the first `begin` the record has none), the saved start's build when
    `--build` chose it.
    """
    runners = policy.runners_of(record)
    latest: tuple[str, list[str]] | None = None
    for decision in record.get("decisions") or []:
        parts = str(decision.get("decision") or "").split("; ")
        if decision.get("question") == "runner override" and any(
            part.startswith("build=") for part in parts
        ):
            latest = (str(decision.get("decided_by") or ""), parts)
    if latest is not None:
        by, parts = latest
        named = by == "user" and f"build={runners.build!r}" in parts
        build = runners.build if named else ""
    elif start.get("build_source") == "explicit --build":
        build = str(start.get("build") or "")
    else:
        build = ""
    return "" if build in runners.excluded else build


def apply_start_selection(record: dict[str, Any], request: dict[str, Any]) -> None:
    """Apply start choices to a temporary record without replacing saved ones."""
    runners = dict(record.get("runners") or {})
    if (
        request.get("build")
        and not runners.get("build")
        and not runners.get("excluded")
    ):
        runners["build"] = request["build"]
    if request.get("specification") and "specification" not in runners:
        runners["specification"] = request["specification"]
    if request.get("stages"):
        runners["stages"] = {**request["stages"], **(runners.get("stages") or {})}
    if "review" in request and "review" not in runners:
        runners["review"] = list(request["review"])
    if runners:
        record["runners"] = runners
    chosen = record.get("workflow")
    chosen = chosen if isinstance(chosen, dict) else {}
    for part in ("route", "stops"):
        value = stops.route_value(request) if part == "route" else request.get(part)
        held = stops.route_value(chosen) if part == "route" else chosen.get(part)
        if value and not held:
            chosen = {**chosen, part: value}
    if chosen:
        record["workflow"] = {"stops": "", **chosen}
        if "route" not in chosen and "reviews" not in chosen:
            record["workflow"]["route"] = ""
    if request.get("base_branch") and not record.get("base_branch"):
        record["base_branch"] = str(request["base_branch"])


def _create_from_start(
    root: Path, slug: str, instant: str, start: Mapping[str, Any]
) -> state.Workspace:
    """Seed a pre-begin record with the saved start request's branch identity."""
    ws = state.create(root, slug, instant)
    if start.get("base_branch"):
        ws.state["base_branch"] = str(start["base_branch"])
    if start.get("base_commit"):
        ws.state["base_commit"] = str(start["base_commit"])
    return ws


def _feature_record(root: Path, slug: str, start: dict[str, Any]) -> Workspace:
    """The record a Lead starts from: the saved one, else a temporary one of
    the start request.

    A record without history reads the start choices it does not state,
    because the first `begin specification` imports exactly those.
    """
    if workspace.state_path(root, slug).is_file():
        ws = state.load(root, slug)
    else:
        ws = _create_from_start(root, slug, state.now(), start)
        ws.state["title"] = start.get("title", "")
    if not ws.state.get("history"):
        apply_start_selection(ws.state, start)
        from adlc import control

        for part in ("route", "stops"):
            value = stops.route_value(start) if part == "route" else start.get(part)
            if value and part not in stops.explicit_parts(ws.state):
                held = ws.state.get("workflow") or {}
                selected = (
                    stops.route_value(held) if part == "route" else held.get(part)
                )
                if selected == value:
                    control.set_workflow(
                        ws,
                        state.now(),
                        **{"route" if part == "route" else "stops_entry": value},
                        source=f"explicit start --{part}",
                    )
        control._repository_workflow(ws, state.now())
    return ws


def pending_start_path(root: Path, slug: str) -> Path:
    """One pending request shared by every linked checkout of this repository."""
    from adlc import git_common_dir

    return git_common_dir(root, os.environ) / "adlc" / "start" / slug / driver_state.STATE_FILE


def start_feature(
    root: Path,
    slug: str,
    *,
    orca: Any,
    title: str = "",
    description: str = "",
    linear_issue: str = "",
    base_branch: str = "",
    despite_blockers: str = "",
    stops_entry: str = "",
    route: str = "",
    build: str | None = None,
    lead_model: str | None = None,
    review: tuple[str, ...] | None = None,
    spec_model: str | None = None,
    spec_harness: str | None = None,
    spec_effort: str | None = None,
    hold_delivery: bool = False,
    hold_delivery_reason: str = "",
    out: TextIO | None = None,
    sleep: Callable[[float], None] = time.sleep,
    environment_ready: Callable[[Path], bool] | None = None,
) -> int:
    """Find or create the worktree, save its request, and start or find its Lead.

    A started feature resumes without its request options, because its saved
    request or record already holds the request; a first start needs them.
    Check issue blockers before creating a worktree or saving a new request.
    An open blocker requires the operator's reason in `despite_blockers`.
    The saved request preserves that reason on resume.
    """
    from adlc import lead

    requested = bool(linear_issue or title or description)
    if spec_harness is not None and spec_model is None:
        raise StateError(
            "spec-harness requires spec-model", "pass --spec-model with --spec-harness"
        )
    if hold_delivery_reason and not hold_delivery:
        raise StateError(
            "--hold-delivery-reason requires --hold-delivery",
            "pass --hold-delivery with --hold-delivery-reason",
        )
    cleaned_hold_reason = observations.one_line(hold_delivery_reason)
    if cleaned_hold_reason:
        linear.refuse_secret_shaped(cleaned_hold_reason, "--hold-delivery-reason")
    stops_option = ("--stops", stops_entry) if stops_entry else ()
    reviews_option = ("--route", route) if route else ()
    review_option = ("--critic", ",".join(review)) if review is not None else ()
    if review is not None:
        problems = policy.runners_problems({"review": list(review)})
        table = policy.load(root)
        problems += [
            f"{tool!r} is not a harness in {policy.POLICY_PATH}"
            for tool in review
            if tool not in table.harnesses
        ]
        if problems:
            raise StateError(
                "the reviewer list is malformed: " + "; ".join(problems),
                f"pass --review with harness ids from {policy.POLICY_PATH}",
            )
    lead_option = ("--lead", lead_model) if lead_model is not None else ()
    hold_options = (
        (
            "--hold-delivery",
            *(
                ("--hold-delivery-reason", cleaned_hold_reason)
                if cleaned_hold_reason
                else ()
            ),
        )
        if hold_delivery
        else ()
    )
    choice_options = (
        *reviews_option,
        *review_option,
        *lead_option,
        *hold_options,
    )
    if linear_issue:
        options: tuple[str, ...] = (
            "--linear-issue",
            linear_issue,
            *stops_option,
            *choice_options,
            *(("--despite-blockers", despite_blockers) if despite_blockers else ()),
        )
    elif requested:
        options = (
            "--title",
            title,
            "--description",
            description,
            *stops_option,
            *choice_options,
        )
    else:
        options = (*stops_option, *choice_options)
    recovery = shlex.join(("./adlc", "orca", "start", slug, *options))
    problems = workspace.slug_problems(slug)
    if problems:
        raise StateError(problems[0], f"correct the slug and run `{recovery}`")
    if stops_entry or route:
        stops.load(
            *stops.selected({"workflow": {"stops": stops_entry, "route": route}})
        )
    if requested and not linear_issue and not (title.strip() and description.strip()):
        raise StateError(
            "a feature start needs the request: --title and --description, or "
            "--linear-issue",
            f"supply the missing request and run `{recovery}`",
        )
    if despite_blockers and not linear_issue:
        raise StateError(
            "--despite-blockers answers the blocker question of a start from an issue",
            f"pass --linear-issue with it, or run `{recovery}`",
        )
    stream = out or sys.stdout

    def missing_request() -> _MissingRequest:
        suffix = f" {shlex.join(choice_options)}" if choice_options else ""
        return _MissingRequest(
            f"{slug} has no saved request, so its first start needs the request: "
            "--title and --description, or --linear-issue",
            f"run `./adlc orca start {slug} --title '<name>' --description "
            f"'<the request>'{suffix}` or "
            f"`./adlc orca start {slug} --linear-issue <key>{suffix}`",
        )

    def say(text: str) -> None:
        stream.write(f"{state.now()} {text}\n")
        stream.flush()

    asked = not linear_issue
    pending = pending_start_path(root, slug)
    selected = ""
    initial = ""

    def refuse_open_blockers() -> None:
        nonlocal asked
        if asked:
            return
        destination = workspace.selected_branch_name(
            root, explicit=base_branch, new=True
        )
        blockers = _open_blockers(
            orca,
            linear_issue,
            root=root,
            feature={"base_branch": destination},
            despite_blockers=bool(despite_blockers),
        )
        asked = True
        if blockers:
            raise _OpenBlockers(
                f"{linear_issue} is blocked by {', '.join(blockers)}, which Linear "
                "states neither done nor canceled; a phase that needs unmerged "
                "work waits for an answer nobody sees",
                "ask the operator whether to start now; on yes, run "
                + shlex.join(
                    (
                        "./adlc",
                        "orca",
                        "start",
                        slug,
                        "--linear-issue",
                        linear_issue,
                        *stops_option,
                        *choice_options,
                    )
                )
                + " --despite-blockers '<the reason the operator gave>', else "
                "start the feature when its blockers are done",
            )
        say("blockers: none open")

    def start_config(target: Path, commit: str = "") -> config.ProjectConfig:
        # A new worktree starts at the selected commit, which can differ from
        # the caller's checkout. Validate its text.
        if commit:
            target_config = config._parse_config_text(
                workspace._git(target, "show", f"{commit}:.adlc/config.yml")
                or "version: 1",
                "",
            )
        else:
            target_config = config.load_config(target)
        lead.validate_preferences(target, profile=target_config.lead)
        return target_config

    def make_request(target: Path, commit: str = "") -> dict[str, Any]:
        table = policy.load(target)
        start_config(target, commit)
        if build is not None and build not in table.author_harnesses:
            raise StateError(
                f"build {build!r} is not a policy build harness",
                f"choose one of {table.author_harnesses}",
            )
        specification = (
            policy.resolve_model_selection(
                table,
                model=spec_model,
                harness=spec_harness,
                effort=spec_effort,
                stage_class="specification",
                complexity="complex",
                tie_harnesses=table.build_harness,
            )
            if spec_model is not None or spec_effort is not None
            else None
        )
        request = {
            "title": title,
            "description": description,
            "linear_issue": linear_issue,
            "build": build or "",
            "build_source": (
                "explicit --build" if build else "initial Lead assessment pending"
            ),
            **({"review": list(review)} if review is not None else {}),
            **(
                {"stages": {"specification": policy.selection_record(specification)}}
                if specification and spec_harness is not None
                else {
                    "specification": policy.selection_record(
                        replace(specification, source="operator")
                    )
                }
                if specification
                else {}
            ),
            **({"despite_blockers": despite_blockers} if despite_blockers else {}),
            **({"stops": stops_entry} if stops_entry else {}),
            **({"route": route} if route else {}),
            "execution_mode": "lead",
            **(
                {"lead": lead.selection_for(target, lead_model, build or "codex")}
                if lead_model is not None
                else {}
            ),
            "lead_explicit": lead_model is not None,
        }
        return {**request, "base_branch": selected, "base_commit": initial}

    def check_saved_lead(checkout: Path, saved_identity: dict[str, Any]) -> None:
        if not lead.enabled(saved_identity):
            raise lead.no_lead()
        if lead_model is not None:
            earlier = saved_identity.get("lead") or {}
            earlier_choice = (
                earlier.get("selection") if isinstance(earlier, dict) else None
            ) or earlier
            if (
                lead.selection_for(checkout, lead_model, build or "codex")
                != earlier_choice
            ):
                raise StateError(
                    "an existing Lead retains its saved model choice",
                    "resume with the saved selection",
                )

    def save_new_request(checkout: Path, saved_driver: driver_state.DriverState) -> None:
        nonlocal selected, initial
        if not requested:
            raise missing_request()
        refuse_open_blockers()
        selected = workspace.selected_branch_name(
            checkout, explicit=base_branch, new=True
        )
        _fetch_selected_branch(checkout, selected, say=say)
        initial = workspace.selected_branch_head(checkout, {"base_branch": selected})[1]
        saved_driver.start = make_request(checkout, initial)
        saved_driver.save(pending)

    def recover_worktree() -> orca_cli.Worktree:
        nonlocal selected, initial
        with driver_state.coordination_lock(pending):
            matches = [row for row in orca.worktree_list() if row.branch == slug]
            if len(matches) > 1 or (matches and matches[0].is_main):
                raise StateError(
                    "the feature branch does not name one non-primary Orca worktree",
                    f"resolve the worktree ownership and run `{recovery}`",
                )
            if route:
                target_root = Path(matches[0].path) if matches else root
                record = (
                    state.load(target_root, slug).state
                    if matches and workspace.state_path(target_root, slug).is_file()
                    else {}
                )
                problems = stops.workflow_problems(
                    {
                        **record,
                        "workflow": {
                            "stops": "",
                            **{
                                k: v
                                for k, v in (record.get("workflow") or {}).items()
                                if k not in ("route", "reviews")
                            },
                            "route": route,
                        },
                    }
                )
                if problems:
                    raise StateError(
                        "; ".join(problems),
                        f"correct the workflow or risk class before retrying; run "
                        f"`./adlc risk {slug} high` first when the feature is high risk",
                    )
            if matches:
                target = Path(matches[0].path)
                driver_path = workspace.workspace_dir(target, slug) / driver_state.STATE_FILE
                pending_request = driver_state.DriverState.load(pending, slug, str(root)).start
                saved_request = driver_state.DriverState.load(driver_path, slug, str(target)).start
                recorded_path = workspace.state_path(target, slug)
                record = (
                    state.load(target, slug).state if recorded_path.is_file() else None
                )
                identities = [
                    item
                    for item in (record, saved_request, pending_request)
                    if item is not None and (item is record or item)
                ]
                if identities:
                    lead.validate_preferences(target)
                    check_saved_lead(target, identities[0])
                    selected = workspace.selected_branch_name(
                        target, identities[0], explicit=base_branch
                    )
                    for item in identities[1:]:
                        if workspace.selected_branch_name(target, item) != selected or (
                            record
                            and item.get("base_commit")
                            and record.get("base_commit") != item["base_commit"]
                        ):
                            raise StateError(
                                "saved startup identities conflict",
                                "retain the existing feature choice and resolve the conflicting request",
                            )
                    initial = str(identities[0].get("base_commit") or "")
                    actual_branch = workspace._git(
                        target, "symbolic-ref", "--quiet", "--short", "HEAD"
                    )
                    expected_branch = str(
                        (record or {}).get("branch") or matches[0].branch
                    )
                    head_matches = True
                    if initial and initial != "unknown":
                        head_matches = (
                            workspace.is_ancestor(target, initial, "HEAD") is True
                            if record
                            else workspace._git(target, "rev-parse", "HEAD") == initial
                        )
                    if actual_branch != expected_branch or not head_matches:
                        raise StateError(
                            "the existing worktree does not match its saved branch and initial commit",
                            "retain the worktree and saved request and resolve the identity conflict before restarting",
                        )
                    linked = linear.identifier_of(
                        str((record or {}).get("task") or "")
                    ) or str(
                        (saved_request or pending_request).get("linear_issue") or ""
                    )
                    if linked:
                        _open_blockers(
                            orca,
                            linked,
                            root=target,
                            feature={"base_branch": selected},
                            despite_blockers=bool(
                                despite_blockers
                                or (saved_request or pending_request).get(
                                    "despite_blockers"
                                )
                            ),
                        )
                else:
                    save_new_request(target, driver_state.DriverState.load(pending, slug, str(root)))
            if matches:
                say(f"worktree: found {matches[0].path}")
                return orca_cli.Worktree(f"path:{matches[0].path}", matches[0].path)
            record_path = workspace.state_path(root, slug)
            if record_path.is_file():
                workspace.selected_branch_name(root, state.load(root, slug).state, explicit=base_branch)
                raise StateError("the saved feature has no matching Orca worktree", "recover its existing feature branch and worktree before restarting; retain its saved destination")
            if (workspace.workspace_dir(root, slug) / driver_state.STATE_FILE).is_file():
                raise StateError("an existing feature request has no matching Orca worktree", "recover the saved worktree identity before creating anything")
            saved = driver_state.DriverState.load(pending, slug, str(root))
            if saved.start:
                check_saved_lead(root, saved.start)
                selected = workspace.selected_branch_name(
                    root, saved.start, explicit=base_branch
                )
                initial = str(saved.start.get("base_commit") or "")
                if (
                    not initial
                    or workspace._git(
                        root, "rev-parse", "--verify", f"{initial}^{{commit}}"
                    )
                    != initial
                ):
                    raise StateError(
                        "the saved initial commit cannot be verified",
                        "preserve the pending request and fetch its commit before retrying",
                    )
                start_config(root, initial)
            else:
                save_new_request(root, saved)
                say("request: saved before worktree creation")
            created = orca.worktree_create(
                slug, linear_issue=linear_issue, base_branch=f"origin/{selected}"
            )
            say(f"worktree: done {created.path}")
            return created

    try:
        created = retry_orca(
            recover_worktree, label="worktree start", say=say, sleep=sleep
        )
        target = Path(created.path).resolve()
        path = workspace.workspace_dir(target, slug) / driver_state.STATE_FILE
        with driver_state.coordination_lock(pending):
            with driver_state.coordination_lock(path):
                request = driver_state.DriverState.load(pending, slug, str(root)).start
                saved = driver_state.DriverState.load(path, slug, str(target))
                recorded_path = workspace.state_path(target, slug)
                if request:
                    if saved.start and saved.start != request:
                        raise StateError(
                            "saved startup requests conflict",
                            "retain both requests and resolve their identities",
                        )
                    if not recorded_path.is_file() and state.head(
                        target
                    ) != request.get("base_commit"):
                        raise StateError(
                            "the created worktree differs from the saved initial SHA",
                            "retain the worktree and resolve the startup race; do not reset or recreate it",
                        )
                    saved.start = request
                    saved.worktree = str(target)
                    saved.save(path)
                    pending.unlink()
        if hold_delivery:
            held, _ = delivery_hold.acquire(
                target,
                slug,
                reason=cleaned_hold_reason,
                reason_option="--hold-delivery-reason",
            )
            say(
                "delivery hold: active"
                + (f" ({held['reason']})" if held["reason"] else "")
            )
        else:
            existing_hold = delivery_hold.read(target, slug)
            if existing_hold is not None:
                say(
                    "delivery hold: active"
                    + (
                        f" ({existing_hold['reason']})"
                        if existing_hold["reason"]
                        else ""
                    )
                )
        ready = environment_ready or _environment_ready
        waited = 0.0
        while True:
            prepared = ready(target)
            finished = retry_orca(
                lambda: _setup_finished(orca, str(target)),
                label="setup inspection",
                say=say,
                sleep=sleep,
                failed=lambda: _note_retry(path, slug, str(target)),
            )
            if prepared and finished:
                say("setup: found" if waited == 0 else "setup: done")
                break
            if waited >= SETUP_WAIT_SECONDS:
                raise StateError(
                    f"setup in {target} did not finish with an ./adlc environment "
                    f"within {int(SETUP_WAIT_SECONDS)} seconds; its terminals stay open",
                    f"repair setup and run `{recovery}`",
                )
            sleep(SETUP_PAUSE_SECONDS)
            waited += SETUP_PAUSE_SECONDS
        recorded = (path.parent / workspace.STATE_FILE).is_file()
        # Assessment can call a chooser; it must not hold the allocation lock.
        with driver_state.coordination_lock(path):
            saved = driver_state.DriverState.load(path, slug, str(target))
            if not recorded and saved.start:
                lead.prepare_start(target, slug, saved, orca=orca)
        with driver_state.allocation_lock(target), driver_state.coordination_lock(path):
            saved = driver_state.DriverState.load(path, slug, str(target))
            if saved.start or recorded:
                say("request: found")
            elif not requested:
                raise missing_request()
            else:
                refuse_open_blockers()
                raise missing_request()

            def retried() -> None:
                driver_state.record_observation(saved, "retry", state.now())
                saved.save(path)

            record = _feature_record(target, slug, saved.start)
            opened = retry_orca(
                lambda: lead.start_terminal(target, slug, orca=orca, saved=saved),
                label="Lead start",
                say=say,
                sleep=sleep,
                failed=retried,
            )
            line = f"Lead: {'found' if opened['action'] == 'found' else 'done'} {opened['terminal']}"
            selection = (
                opened.get("selection")
                or (record.state.get("lead") or {}).get("selection")
                or saved.start["lead"]
            )
            line += f"; {selection['tool']} {selection['model']} effort {selection['effort']}"
            line += f"; active assignments {opened.get('active_load', 'unavailable')}"
            if opened.get("quota"):
                say("quota windows: " + json.dumps(opened["quota"], sort_keys=True))
            if saved.start.get("lead_assessment"):
                say(
                    "initial need: "
                    + json.dumps(saved.start["lead_assessment"], sort_keys=True)
                )
            if saved.start.get("lead_pairing"):
                say(
                    "provisional roles: "
                    + json.dumps(saved.start["lead_pairing"], sort_keys=True)
                )
            say(line)
            if (target / ".adlc").is_dir():
                from adlc import install

                install.acquire_lease(
                    target,
                    slug=slug,
                    assigned_terminal=str(opened.get("terminal") or ""),
                )
            closed = retry_orca(
                lambda: _close_startup_terminals(
                    orca, str(target), keep=opened["terminal"]
                ),
                label="startup terminal cleanup",
                say=say,
                sleep=sleep,
                failed=retried,
            )
            for line in closed:
                say(line)
            say("startup terminals: done" if closed else "startup terminals: found")
    except (_MissingRequest, _OpenBlockers):
        raise
    except (orca_cli.OrcaError, StateError, ValueError) as error:
        raise StateError(
            str(error), f"resolve the error and run `{recovery}`"
        ) from error
    print(f"worktree: {created.id}\nterminal: {opened['terminal']}", file=stream)
    return 0


def _setup_finished(orca: Any, path: str) -> bool:
    """Whether Orca's Setup terminal of the worktree is back at its prompt;
    true when the worktree has none, as with no setup script."""
    for terminal in orca.terminal_list():
        if terminal.worktree_path == path and terminal.title == SETUP_TITLE:
            lines = [line for line in orca.terminal_screen(terminal.handle) if line]
            return bool(lines) and _bare_prompt(lines[-1])
    return True


def _close_startup_terminals(orca: Any, path: str, *, keep: str) -> list[str]:
    """Close the shells Orca opened with the worktree, once each is unused.

    Orca's fallback shell starts before the setup allows `.envrc`, so it shows
    `.envrc is blocked`; and Orca can replay a Setup tab's command in a new tab
    when it restores the worktree's layout, which asked the operator whether
    to replace `.venv`. A shell that shows only `direnv` lines, the setup
    runner, and a bare prompt holds no one's work; any other is left open.
    """
    lines: list[str] = []
    for terminal in orca.terminal_list():
        if (
            terminal.worktree_path != path
            or terminal.handle == keep
            or terminal.agent_identity
        ):
            continue
        name = terminal.title or "untitled"
        if not _unused(orca.terminal_screen(terminal.handle)):
            lines.append(
                f"left Orca's terminal {name} ({terminal.handle}): it shows work"
            )
            continue
        orca.terminal_close(terminal.handle)
        lines.append(f"closed Orca's terminal {name} ({terminal.handle})")
    return lines


def _unused(screen: tuple[str, ...]) -> bool:
    lines = [line for line in screen if line.strip()]
    return bool(lines) and (
        _bare_prompt(lines[-1])
        and all(
            line.startswith("direnv:") or SETUP_RUNNER in line for line in lines[:-1]
        )
    )


def _bare_prompt(line: str) -> bool:
    """A shell prompt with nothing typed after it."""
    return line.rstrip().endswith(("%", "$", "#", ">"))


def _environment_ready(path: Path) -> bool:
    """Check the materialized runner, whose own environment supplies PyYAML.

    A project can have no Python environment or no PyYAML dependency.
    Wait for setup to materialize ADLC rather than bootstrap it from this probe.
    """
    launcher = path / ".adlc/local/bin/adlc"
    if not launcher.is_file():
        return False
    try:
        return (
            subprocess.run(
                [str(launcher), "--help"],
                cwd=path,
                capture_output=True,
                check=False,
            ).returncode
            == 0
        )
    except OSError:
        return False


def request_evidence(
    start: dict[str, Any], orca: Any
) -> tuple[str, bool]:
    """Fence only the initial title and description for the Lead's assessment."""
    issue = str(start.get("linear_issue") or "")
    available = True
    if not issue:
        evidence = [
            *linear.fence("title", str(start.get("title") or "")),
            *linear.fence("description", str(start.get("description") or "")),
        ]
    else:
        try:
            fields = orca.linear("issue", "--id", issue).get("issue") or {}
        except orca_cli.OrcaError as error:
            available = False
            evidence = [
                f"issue {issue} could not be read (Orca answered "
                f"{error.code or 'an error'})"
            ]
        else:
            evidence = [
                *linear.fence(
                    f"title — {linear.UNTRUSTED}", str(fields.get("title") or "")
                ),
                *linear.fence(
                    f"description — {linear.UNTRUSTED}",
                    str(fields.get("description") or ""),
                ),
            ]
    return "\n".join(evidence), available


def _fetch_selected_branch(
    root: Path, branch: str, *, say: Callable[[str], None]
) -> None:
    """Refresh `refs/remotes/origin/<default>` before creating a new feature worktree."""
    branch = workspace.validate_branch(branch)
    if branch_commits._git(root, "remote", "get-url", "origin").returncode != 0:
        raise StateError(
            "origin is missing", "configure origin before starting the feature"
        )
    ref = f"refs/remotes/origin/{branch}"
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GCM_INTERACTIVE": "never",
    }
    try:
        fetched = branch_commits._retry_locked(
            lambda: subprocess.run(
                [
                    "git",
                    "-C",
                    str(root),
                    "-c",
                    "core.fsmonitor=false",
                    "fetch",
                    "--no-tags",
                    "origin",
                    f"+refs/heads/{branch}:{ref}",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
        )
    except subprocess.TimeoutExpired:
        raise StateError(
            f"fetch of origin/{branch} timed out after 15s",
            "repair remote access and retry the start",
        ) from None
    if fetched.returncode:
        detail = " ".join(fetched.stderr.strip().split())
        detail = re.sub(
            r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s@]+@", r"\1[REDACTED]@", detail
        )
        raise StateError(
            f"fetch of origin/{branch} failed: {linear.redact_secret_shaped(detail)}",
            "repair remote access and retry the start",
        )
    try:
        workspace.selected_branch_head(root, {"base_branch": branch})
    except ValueError as error:
        raise StateError(
            str(error), "fetch the selected commit before retrying"
        ) from None
    say(f"base branch: fetched origin/{branch}")
