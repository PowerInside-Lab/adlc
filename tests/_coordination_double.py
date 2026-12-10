"""The coordination doubles the ADLC suite shares.

A scripted fake of the Orca client, the commands a scripted worker runs, and
the fixture feature's names. The coordination tests, the merge tests, and the
shared `repo` fixture read them; the leading underscore keeps pytest from
collecting this module.

Shared names: `SLUG`, `TITLE`, `PLAN`, and `REVIEW` (the fixture feature);
`_git`, `_write`, and `_adlc` (repository helpers); and the worker builders
(`_done`, `_heartbeats`, `_close_worker`, `_plan_worker`,
`_review_worker`, `_implementation_worker`, `_approve`, and the others below).

A review report needs these sections, as `REVIEW` shows them: `## Findings`,
`## Verdict`, `## Simplicity result` whose first non-empty line is `Result:
pass` or `Result: fail`, and `## Confirmed finding decisions` with its table
header. A review entry needs these steps, as `_review_worker` shows them:
`begin <review stage>`, the report written, `finish --verdict --notes --tool
--review <report>`, and `commit`.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import yaml

from adlc import (
    control,
    coordination,
    merge,
    operator_record,
    orca_cli,
    state,
    workflow_rules,
)

SLUG = "demo"
TITLE = "Demo feature"
#: The Claude Code session of a worker that shows a question.
WORKER_SESSION = "11111111-2222-4333-8444-555555555555"
PLAN = "# Plan — demo\n\n## ph1-first — First\n\nEstimate: 30 min\n\n### Requirement protected\n\nx.\n\n### Scope\n\nx.\n\n### Files\n\nx.\n\n### Migrations\n\nx.\n\n### Tests and automated checks\n\nx.\n\n### Definition of done\n\nx.\n\n### Rollback\n\nx.\n\n### Wire, acceptance, console, and security impact\n\nx.\n\n"
REVIEW = """# plan-review review — demo

## Findings

## Verdict

approve.

## Simplicity result

Result: pass

- Clear checks: all.

## Confirmed finding decisions

| Finding | Decision | Decided by |
| --- | --- | --- |
"""


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout.strip()


def _current_review_fixture(root: Path, relative: str, text: str) -> str:
    """Give existing fixture reports the current contract before completion.

    Malformed and historical-report tests can write their literal bytes directly.
    This changes fixture construction only, not production report acceptance.
    """
    from adlc import brief, documents, lifecycle

    path = Path(relative)
    stage = next(
        (
            name
            for name in sorted(workflow_rules.CRITIC_STAGES, key=len, reverse=True)
            if path.name.startswith(name)
        ),
        "",
    )
    record_path = path.parent / "adlc.yml"
    if (
        not stage
        or "## Verdict" not in text
        or "## Review context" in text
        or not (root / record_path).is_file()
    ):
        return text
    record = yaml.safe_load((root / record_path).read_text())
    ws = state.load(root, record["slug"])
    run = lifecycle.open_run(record)
    target = str(run.get("target") or "") if run and run.get("stage") == stage else ""
    phases = (
        tuple(run.get("phases") or [])
        if run and run.get("stage") == stage
        else brief.resolve_target(ws, stage, target).phases
    )
    if stage.startswith("code-") and not phases:
        phases = tuple(
            sorted(
                {
                    p
                    for e in record.get("history") or []
                    if e.get("stage") == "implement"
                    for p in e.get("phases") or []
                }
            )
        )
    context = workflow_rules.review_context(record, stage, phases)
    scope = next(iter(context.rounds), "")
    prefix = f"## Review context\n\nObject: {context.object}\n\n| Scope | Round | Examination |\n| --- | --- | --- |\n"
    prefix += "".join(
        f"| {key} | {number} | {'first' if number == 1 else 'returning'} |\n"
        for key, number in context.rounds.items()
    )
    prefix += "\nNew requirements: none\n\n## Earlier finding checks\n\n| Finding | Report | Decision | Result | Evidence | Blocks | Scope |\n| --- | --- | --- | --- | --- | --- | --- |\n"
    prior = ", ".join(e["review"] for e in context.previous) or "none"
    passes = (
        ", ".join(
            str(n)
            for n in sorted(
                {p["seq"] for e in context.previous for p in e.get("resolution") or []}
            )
        )
        or "none"
    )
    prefix = prefix.replace(
        "New requirements: none",
        f"New requirements: none\nPrior reports: {prior}\nResolve references: {passes}\nAffected older closures: none",
    )
    seen = set()
    for entry in context.previous:
        report = root / entry["review"]
        rows = documents.finding_decision_rows(
            report.read_text().split(documents.CONFIRMED_HEADING)[-1]
        )
        for identifier in workflow_rules.unresolved_findings(entry):
            if identifier not in seen and identifier in rows:
                prefix += f"| {identifier} | {entry['review']} | {rows[identifier].decision} | retained-decision | unchanged fixture evidence | no | {scope} |\n"
                seen.add(identifier)
    if "## Request check" not in text:
        prefix += (
            "\n## Request check\n\nMeets the request: yes\n\n"
            "Defects: none beyond the findings below.\n"
            "Can be removed: nothing.\n"
        )
    if "## Findings" not in text:
        text = "## Findings\n\n" + text
    # A fixture's own later `Scope revision` line wins: the parser keeps the
    # last value it reads under a heading.
    text = re.sub(
        r"(### [FSK][0-9]+[^\n]*\n)",
        rf"\1\n- Scope: {scope}\n- Basis: required-result\n- Evidence: fixture obligation and counterexample\n- Scope revision: none\n",
        text,
    )
    # Existing report constants are reused across critics; give each its own
    # stage vocabulary rather than accept mismatched production verdicts.
    verdict = next(
        (
            line.strip().strip("*_").rstrip(".").lower()
            for line in documents.review_sections(text).get("Verdict", [])
            if line.strip()
        ),
        "",
    )
    if stage == "code-review":
        replacement = {"approve": "ship", "reject": "do not ship"}.get(verdict, verdict)
    elif "security" in stage:
        replacement = {"approve": "security-approved", "ship": "security-approved"}.get(
            verdict, verdict
        )
    else:
        replacement = {"do not ship": "reject", "ship": "approve"}.get(verdict, verdict)
    if documents.read_findings(text) and replacement in {"ship", "approve"}:
        replacement = "do not ship" if stage == "code-review" else "reject"
    if "security" in stage:
        replacement = (
            ("must-fix" if stage == "code-security-review" else "rework required")
            if any(f.action == "act" for f in documents.read_findings(text))
            else "security-approved"
        )
    text = re.sub(
        r"(## Verdict\s*\n)([^#]*?)(?=\n##|\Z)", rf"\1\n{replacement}\n", text, count=1
    )
    if "## Author fixes" not in text:
        text += "\n## Author fixes\n\nNone.\n"
    return prefix + "\n" + text


def _write(root: Path, path: str, text: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_current_review_fixture(root, path, text), encoding="utf-8")


#: The identity each scripted worker states, so a producer's provider is real.
IDENTITY = {
    "claude-code": ("--model", "claude-opus-5-5", "--effort", "xhigh"),
    "codex": ("--model", "gpt-6-astra", "--effort", "ultra"),
    "grok": ("--model", "grok-4.7", "--effort", "high"),
    "antigravity": ("--model", "gemini-4-neon", "--effort", "high"),
}


def _adlc(root: Path, *argv: str) -> int:
    arguments = list(argv)
    if arguments and arguments[0] in ("begin", "finish") and "--tool" in arguments:
        tool = arguments[arguments.index("--tool") + 1]
        if arguments[0] == "finish" or "specification" not in arguments:
            arguments += list(IDENTITY.get(tool, ()))
    return control.main(arguments, root=root)


# --- the fake Orca ------------------------------------------------------------------


class FakeOrca:
    executable = "/usr/bin/false"

    """The Orca client the coordinator talks to, scripted per test."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.current: orca_cli.Run | None = None
        self.state_path: Path | None = None
        self.runs: list[orca_cli.Run] = []
        self.terminals: dict[str, orca_cli.Terminal] = {}
        self.live: set[str] = set()
        self.dispatches: dict[str, orca_cli.Dispatch] = {}
        self.shown: dict[str, orca_cli.Dispatch] = {}
        self.fail_show: dict[str, orca_cli.OrcaError] = {}
        self.requests: dict[str, orca_cli.Request] = {}
        self.queue: deque[Any] = deque()
        self.fail_start: orca_cli.OrcaError | None = None
        self.lose_start: orca_cli.OrcaError | None = None
        self.blocked: list[str] = []
        self.agents: list[orca_cli.Agent] = []
        # Headless critics the driver runs as processes, in order.
        self.critics: deque[Any] = deque()
        self.counters: dict[str, int] = {}
        self.on_answer_attention: Any = None
        self.last_dispatch = ""
        self.keep_open: set[str] = set()
        # Consuming checks save their response under the original request.
        self.inbox: deque[orca_cli.Delivery] = deque()
        self.retries: list[str] = []
        # What each terminal shows, for the start's check of Orca's own shells.
        self.screens: dict[str, list[str]] = {}
        self.exit_checkpoints: set[str] = set()
        # Whether a closed feature's delivery is finished, as `observe`, the
        # test's stand-in for `merge.observe`, reports it.
        self.delivered = False
        # The Linear issues `linear` reads, by key: each with its `state` and
        # its `relations`, in the shape `orca linear issue --json` answers.
        self.issues: dict[str, dict[str, Any]] = {}

    def observe(self, ws: Any) -> merge.Prepared:
        """`merge.observe` without Git or Orca: the delivery `delivered` states."""
        remaining = () if self.delivered else ("merge", "push-main")
        return merge.Prepared(
            source_ref=SLUG,
            source=state.head(ws.root),
            target_ref="main",
            target=state.head(ws.root),
            remaining=remaining,
            completion="ENG-12 has the completion comment and is Done",
        )

    def verified_merge(self, ws: Any) -> str:
        """The fixture's observed default-branch commit."""
        return state.head(ws.root)

    def _next(self, prefix: str) -> str:
        self.counters[prefix] = self.counters.get(prefix, 0) + 1
        return f"{prefix}_{self.counters[prefix]}"

    # runs
    def run_current(self) -> orca_cli.Run | None:
        self.calls.append(("run_current",))
        return self.current

    def run_list(self) -> tuple[orca_cli.Run, ...]:
        self.calls.append(("run_list",))
        return tuple(self.runs)

    def run_create(self, objective: str, *, retry_request: str = "") -> orca_cli.Run:
        self.calls.append(("run_create", objective))
        run = orca_cli.Run(self._next("run"), objective)
        self.runs.append(run)
        self.current = run
        return run

    def run_use(self, run_id: str) -> orca_cli.Run:
        self.calls.append(("run_use", run_id))
        self.current = orca_cli.Run(run_id)
        return self.current

    # terminals
    def terminal_create(
        self, text: str, title: str, *, worktree: str = "active"
    ) -> orca_cli.Terminal:
        terminal = orca_cli.Terminal(self._next("term"), title=title)
        self.calls.append(("terminal_create", text, title, worktree))
        self.terminals[terminal.handle] = terminal
        return terminal

    def terminal_wait_idle(self, handle: str, timeout_ms: int) -> orca_cli.Wait:
        self.calls.append(("terminal_wait_idle", handle))
        if self.blocked:
            return orca_cli.Wait(False, self.blocked.pop(0))
        return orca_cli.Wait(True)

    def terminal_list(self) -> tuple[orca_cli.Terminal, ...]:
        self.calls.append(("terminal_list",))
        return tuple(self.terminals.values())

    def terminal_close(self, handle: str) -> None:
        self.calls.append(("terminal_close", handle))
        self.terminals.pop(handle, None)

    def terminal_screen(self, handle: str) -> tuple[str, ...]:
        self.calls.append(("terminal_screen", handle))
        return tuple(self.screens.get(handle, ()))

    def terminal_rename(self, handle: str, title: str) -> None:
        self.calls.append(("terminal_rename", handle, title))
        if handle in self.terminals:
            self.terminals[handle] = replace(self.terminals[handle], title=title)

    # workers
    def worker_start(
        self,
        spec: str,
        title: str,
        *,
        worktree: str,
        terminal: str = "",
        timeout_ms: int,
        agent: str = "",
        model: str = "",
        effort: str = "",
        task_id: str = "",
        retry_request: str = "",
        keep_open: bool = False,
    ) -> orca_cli.Dispatch:
        new_task_id = self._next("task")
        if agent:
            terminal = self._next("term")
            self.terminals[terminal] = orca_cli.Terminal(
                terminal, title=f"worker-{new_task_id}"
            )
        self.calls.append(
            (
                "worker_start",
                spec,
                title,
                terminal,
                retry_request,
                agent,
                model,
                effort,
                worktree,
            )
        )
        if "You are an ADLC critic." in spec and self.critics:
            critic = self.critics.popleft()

            def complete(fake):
                result = critic(fake)
                return (
                    result
                    if isinstance(result, orca_cli.Delivery)
                    else _done(fake.last_dispatch, "commit: HEAD\npaths: none")
                )

            self.queue.appendleft(complete)
        if self.fail_start is not None:
            error, self.fail_start = self.fail_start, None
            raise error
        dispatch = orca_cli.Dispatch(
            self._next("ctx"),
            run_id=self.current.id if self.current else "",
            task_id=new_task_id,
            state="ready",
            terminal=terminal,
            terminal_state="active",
            liveness="live",
            request_id=retry_request,
        )
        self.dispatches[dispatch.dispatch_id] = dispatch
        self.live.add(dispatch.dispatch_id)
        self.last_dispatch = dispatch.dispatch_id
        if keep_open:
            self.keep_open.add(dispatch.dispatch_id)
        if self.lose_start is not None:
            error, self.lose_start = self.lose_start, None
            self.requests[retry_request] = orca_cli.Request(
                retry_request,
                "completed",
                receipt={
                    "dispatchId": dispatch.dispatch_id,
                    "taskId": dispatch.task_id,
                    "terminal": terminal,
                    "state": dispatch.state,
                    "requestId": retry_request,
                },
            )
            raise error
        return dispatch

    def worker_list_all(self, run_id: str) -> tuple[orca_cli.Dispatch, ...]:
        self.calls.append(("worker_list_all", run_id))
        return tuple(
            (
                d
                if d.dispatch_id in self.live
                else orca_cli.Dispatch(d.dispatch_id, terminal_state="retained")
            )
            for d in self.dispatches.values()
        )

    def worker_show(self, dispatch_id: str) -> orca_cli.Dispatch:
        self.calls.append(("worker_show", dispatch_id))
        if dispatch_id in self.fail_show:
            raise self.fail_show[dispatch_id]
        shown = self.shown.get(dispatch_id) or (
            self.dispatches[dispatch_id]
            if dispatch_id in self.live
            else orca_cli.Dispatch(dispatch_id, state="settled", liveness="exited")
        )
        known = self.dispatches.get(dispatch_id)
        if known:
            shown = replace(
                shown,
                task_id=shown.task_id or known.task_id,
                terminal=shown.terminal or known.terminal,
                run_id=shown.run_id or known.run_id,
            )
        if not shown.receipt:
            shown = replace(
                shown,
                receipt={
                    "observation": {"agentWait": None},
                    "projection": {
                        "resource": {
                            "state": "owned",
                            "terminalState": shown.terminal_state or "active",
                        }
                    },
                },
            )
        return shown

    def worker_read(self, dispatch_id: str) -> orca_cli.Transcript:
        self.calls.append(("worker_read", dispatch_id))
        return orca_cli.Transcript(dispatch_id, "source-1", True, True)

    def worker_stop(self, dispatch_id: str) -> dict[str, Any]:
        self.calls.append(("worker_stop", dispatch_id))
        self.live.discard(dispatch_id)
        self.shown.pop(dispatch_id, None)
        return {"dispatchId": dispatch_id, "state": "stopped"}

    def worker_abandon(self, dispatch_id: str, *, retry_request: str) -> dict[str, Any]:
        self.calls.append(("worker_abandon", dispatch_id, retry_request))
        self.live.discard(dispatch_id)
        return {"dispatchId": dispatch_id, "state": "abandoned"}

    def worker_release(
        self, dispatch_id: str, *, retry_request: str = ""
    ) -> dict[str, Any]:
        self.calls.append(("worker_release", dispatch_id))
        self.live.discard(dispatch_id)
        return {"dispatchId": dispatch_id, "state": "retained"}

    def worker_retain(
        self, dispatch_id: str, *, retry_request: str = ""
    ) -> dict[str, Any]:
        self.calls.append(("worker_retain", dispatch_id))
        self.live.discard(dispatch_id)
        return {"dispatchId": dispatch_id, "state": "retained"}

    def request_show(self, request_id: str) -> orca_cli.Request:
        self.calls.append(("request_show", request_id))
        return self.requests.get(request_id, orca_cli.Request(request_id, "absent"))

    # messages
    def check(
        self, *, retry_request: str, run_id: str, terminal: str = ""
    ) -> orca_cli.Delivery:
        self.calls.append(("check", retry_request))
        self.retries.append(retry_request)
        request = self.requests.get(retry_request)
        if request and request.status == "completed":
            return orca_cli.Orca.decode_delivery(request.receipt, run_id)
        delivery = self.inbox.popleft() if self.inbox else orca_cli.Delivery("", ())
        messages = []
        for message in delivery.messages:
            known = self.dispatches.get(message.dispatch_id)
            if (
                known is None
                and self.state_path is not None
                and self.state_path.is_file()
            ):
                local = coordination.DriverState.load(
                    self.state_path, SLUG, str(self.state_path.parents[3])
                )
                assigned = local.assignment
                if assigned is not None and assigned.dispatch_id == message.dispatch_id:
                    known = orca_cli.Dispatch(
                        assigned.dispatch_id,
                        terminal=assigned.terminal,
                        task_id=assigned.task_id,
                        run_id=local.run_id,
                    )
            if (
                known
                and message.type != "status"
                and not message.from_handle
                and not message.payload.get("taskId")
            ):
                message = replace(
                    message,
                    from_handle=known.terminal,
                    payload={**message.payload, "taskId": known.task_id},
                )
            messages.append(message)
        delivery = replace(delivery, messages=tuple(messages), run_id=run_id)
        receipt = {
            "runId": run_id,
            "deliveryId": delivery.delivery_id or None,
            "messages": [asdict(message) for message in messages],
            "count": len(messages),
            "timedOut": delivery.timed_out,
            "cancelled": False,
            "connectionLost": delivery.lost,
            "replayed": False,
            **({"deliveryAcknowledged": True} if messages else {}),
        }
        self.requests[retry_request] = orca_cli.Request(
            retry_request, "completed", receipt, "orchestration.check"
        )
        return delivery

    def send_answer_attention(
        self, *, run_id: str, terminal: str, answered: str
    ) -> str:
        """The status message a question hook sends to the Run at an answer."""
        self.calls.append(("send_answer_attention", run_id, terminal, answered))
        if self.on_answer_attention is not None:
            self.on_answer_attention()
        return self._next("msg")

    # linear
    def linear(self, *args: str, stdin: str | None = None) -> dict[str, Any]:
        """`orca linear issue --id <key> [--relations]` from `issues`, with the
        text and reference fields Orca returns; an unknown key fails as Orca
        does."""
        self.calls.append(("linear", *args))
        key = args[2] if args[:2] == ("issue", "--id") else ""
        if key not in self.issues:
            raise orca_cli.OrcaError(
                ("linear", *args), exit_code=1, code="linear_issue_not_found"
            )
        issue = self.issues[key]
        answer: dict[str, Any] = {
            "issue": {
                "identifier": key,
                "title": issue.get("title", key),
                "description": issue.get("description", ""),
                "url": f"https://linear.app/demo/issue/{key}",
                "state": issue["state"],
            },
            "inlineMedia": issue.get("media", []),
        }
        if "--relations" in args:
            answer["relations"] = issue.get("relations", [])
        return answer

    # worktrees
    def worktree_create(
        self, name: str, *, linear_issue: str = "", base_branch: str = ""
    ) -> orca_cli.Worktree:
        """A new worktree with the two shells Orca opens with it: the Setup
        terminal, back at its prompt after the runner, and the fallback shell
        that started before the setup allowed `.envrc`."""
        self.calls.append(("worktree_create", name, linear_issue))
        path = f"/w/{name}"
        prompt = f"dima@mac {name} %"
        for handle, title, screen in (
            (
                "term_setup",
                "Setup",
                [
                    BLOCKED.format(path=path),
                    f"{prompt} bash /r/.git/worktrees/{name}/orca/setup-runner.sh",
                    f"direnv: loading {path}/.envrc",
                    prompt,
                ],
            ),
            ("term_first", "Terminal 1", [BLOCKED.format(path=path), prompt]),
        ):
            self.terminals[handle] = orca_cli.Terminal(
                handle, title=title, worktree_path=path
            )
            self.screens.setdefault(handle, screen)
        return orca_cli.Worktree(f"repo1::{path}", path)

    def worktree_ps(self, path: str) -> tuple[orca_cli.Agent, ...]:
        self.calls.append(("worktree_ps", path))
        return tuple(self.agents)

    def worktree_set(
        self, *, worktree: str, comment: str, workspace_status: str
    ) -> None:
        self.calls.append(("worktree_set", comment, workspace_status, worktree))


#: The line a shell prints when it starts before the setup allowed `.envrc`.
BLOCKED = (
    "direnv: error {path}/.envrc is blocked. Run `direnv allow` to approve its content"
)


def _done(
    dispatch_id: str,
    body: str = "",
    outcome: str = "succeeded",
    delivery: str = "d",
    *,
    message_id: str = "msg",
    created_at: str = "",
) -> orca_cli.Delivery:
    payload = {"dispatchId": dispatch_id, "outcome": outcome}
    message = orca_cli.Message(
        id=message_id,
        type="worker_done",
        subject="done",
        body=body,
        payload=payload,
        created_at=created_at,
    )
    return orca_cli.Delivery(delivery, (message,))


def _heartbeats(
    delivery: str, count: int, dispatch_id: str = "ctx_plan"
) -> orca_cli.Delivery:
    """A Delivery of `count` heartbeats and no other message."""
    messages = tuple(
        orca_cli.Message(
            id=f"hb{n}",
            type="heartbeat",
            subject="alive",
            body="",
            payload={"dispatchId": dispatch_id},
        )
        for n in range(count)
    )
    return orca_cli.Delivery(delivery, messages)


# --- scripted workers -------------------------------------------------------------


def _close_worker(root: Path, *, commit: bool = True):
    """Write a close entry and retrospective, with an optional real commit."""

    def worker(fake: FakeOrca):
        ws = state.load(root, SLUG)
        ws.state.update(status="closed", stage="close", execution=[])
        ws.state["history"].append(
            {
                **ws.state["history"][0],
                "seq": state.next_seq(ws.state),
                "stage": "close",
                "verdict": "closed",
            }
        )
        ws.state["history"][-1].pop("workflow_calculation", None)
        report = f"docs/features/{SLUG}/retrospective.md"
        ws.state["documents"]["retrospective"] = report
        _write(
            root,
            report,
            "# Retrospective\n\n## Summary\n\nClosed.\n\n## Problems\n\nNone.\n\n"
            "## Follow-ups\n\nNone.\n\n## What happened\n\nClosed.\n\n## Measures\n\nUnavailable.\n",
        )
        state.save(ws)
        if commit:
            assert (
                _adlc(root, "commit", SLUG, "--message", "close(demo): close record")
                == 0
            )
        return _done(fake.last_dispatch, "commit: HEAD")

    return worker


def _plan_worker(
    root: Path,
    *,
    commit: bool = True,
    paths: str = "none",
    extra_dirt: bool = False,
    tool: str = "claude-code",
    outside: str = "",
    edit_after_commit: bool = False,
) -> Callable[[FakeOrca], orca_cli.Delivery]:
    def worker(fake: FakeOrca) -> orca_cli.Delivery:
        assert _adlc(root, "begin", "plan", SLUG, "--tool", tool) == 0
        _write(root, f"docs/features/{SLUG}/plan.md", PLAN)
        if outside:
            _write(root, outside, "print('planned')\n")
        assert (
            _adlc(
                root,
                "finish",
                SLUG,
                "--verdict",
                "planned",
                "--notes",
                "Planned.",
                "--tool",
                tool,
                "--document",
                f"plan=docs/features/{SLUG}/plan.md",
            )
            == 0
        )
        if extra_dirt:
            _write(root, "src/app.py", "print('dirty')\n")
        if commit:
            selection = ("--paths", outside) if outside else ()
            assert (
                _adlc(
                    root, "commit", SLUG, "--message", "plan(demo): planned", *selection
                )
                == 0
            )
        if edit_after_commit:
            _write(root, f"docs/features/{SLUG}/plan.md", PLAN + "\nLater edit.\n")
        return _done(
            fake.last_dispatch,
            f"commit: {_git(root, 'rev-parse', 'HEAD')}\npaths: {'none' if paths == 'none' else json.dumps([paths])}",
        )

    return worker


def _review_worker(
    root: Path,
    *,
    tool: str = "codex",
    while_running: Callable[[], None] | None = None,
) -> Callable[[FakeOrca], orca_cli.Delivery]:
    def worker(fake: FakeOrca) -> orca_cli.Delivery:
        assert _adlc(root, "begin", "plan-review", SLUG, "--tool", tool) == 0
        if while_running:
            while_running()
        _write(root, f"docs/features/{SLUG}/plan-review.md", REVIEW)
        assert (
            _adlc(
                root,
                "finish",
                SLUG,
                "--verdict",
                "approve",
                "--notes",
                "Approved.",
                "--tool",
                tool,
                "--review",
                f"docs/features/{SLUG}/plan-review.md",
            )
            == 0
        )
        assert (
            _adlc(root, "commit", SLUG, "--message", "plan-review(demo): approved") == 0
        )
        return _done(fake.last_dispatch, "commit: HEAD\npaths: none")

    return worker


def _implementation_worker(
    root: Path, *, tool: str = "claude-code"
) -> Callable[[FakeOrca], orca_cli.Delivery]:
    def worker(fake: FakeOrca) -> orca_cli.Delivery:
        assert _adlc(root, "begin", "implement", SLUG, "--tool", tool) == 0
        assert _adlc(root, "phase", "start", SLUG, "ph1-first") == 0
        _write(root, "src/app.py", "print('two')\n")
        assert _adlc(root, "phase", "end", SLUG, "ph1-first") == 0
        _write(
            root,
            f"docs/features/{SLUG}/operator-note.md",
            "# note\n\n- Developer console impact: none — fixture.\n- Acceptance impact: none — fixture.\n",
        )
        assert (
            _adlc(
                root,
                "finish",
                SLUG,
                "--verdict",
                "done",
                "--notes",
                "Done.",
                "--tool",
                tool,
                "--document",
                f"operator_note=docs/features/{SLUG}/operator-note.md",
                "--phases",
                "ph1-first",
            )
            == 0
        )
        assert (
            _adlc(
                root,
                "commit",
                SLUG,
                "--message",
                "implement(demo): done",
                "--paths",
                "src/app.py",
            )
            == 0
        )
        return _done(fake.last_dispatch, 'commit: HEAD\npaths: ["src/app.py"]')

    return worker


def _approve(repo: Path) -> None:
    """The operator's `go`, as the worker that presented the approval records it."""
    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0


def _shows_question(
    repo: Path, terminal: str, orca: Any, session: str = WORKER_SESSION
) -> None:
    """A worker in `terminal` shows a question; its hook records the display."""
    shown = {
        "tool_name": "AskUserQuestion",
        "tool_input": {
            "questions": [
                {
                    "header": "Scope",
                    "question": "Proceed with the saved scope?",
                    "options": [
                        {"label": "Proceed", "description": "Keep the scope."},
                        {"label": "Explain", "description": "Keep it pending."},
                    ],
                }
            ]
        },
        "hook_event_name": "PreToolUse",
        "session_id": session,
    }
    environ = {orca_cli.TERMINAL_HANDLE: terminal}
    assert operator_record.display(shown, repo, environ, orca) == ""


def _interrupted_decision(
    repo: Path, monkeypatch: Any, *, wait: bool = True, live: bool = False
) -> tuple[coordination.WorkerCoordinator, coordination.Assignment]:
    """A plan worker whose open questions wait for the operator reported
    failure, and Orca shows its Dispatch failed. Its agent exited, so recovery
    presents the questions again in a new terminal, unless `live` keeps the
    agent alive in its terminal, where the operator answers instead."""
    assert _adlc(repo, "approve", SLUG, "--answer", "go") == 0
    ctx = coordination.WorkerCoordinator(repo, SLUG, orca=FakeOrca())
    assert (
        coordination.launch(repo, SLUG, orca=ctx.orca, context=ctx)["action"] == "await"
    )
    old = ctx.driver.assignment
    assert old is not None
    monkeypatch.setattr(orca_cli, "Orca", lambda: ctx.orca)
    monkeypatch.setenv("ORCA_TERMINAL_HANDLE", old.terminal)
    assert _adlc(repo, "begin", "plan", SLUG, "--tool", old.tool) == 0
    for klass in ("product", "engineering-structural"):
        assert (
            _adlc(
                repo,
                "question",
                "add",
                SLUG,
                "Proceed with the saved scope?",
                "--class",
                klass,
                "--default",
                "Proceed",
            )
            == 0
        )
    if wait:
        _shows_question(repo, old.terminal, ctx.orca)
    ctx.driver = coordination.DriverState.load(ctx.state_path, SLUG, str(repo))
    old = ctx.driver.assignment
    assert old is not None and old.run_seq
    assert len(old.decision["question_ids"]) == 2
    old.report, old.report_outcome = "Interrupted while presenting", "failed"
    ctx.driver.save(ctx.state_path)
    ctx.orca.shown[old.dispatch_id] = replace(
        ctx.orca.dispatches[old.dispatch_id],
        state="failed",
        liveness="live" if live else "exited",
    )
    return ctx, old
