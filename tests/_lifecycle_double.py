"""The doubles and the fixture feature that the ADLC suite shares.

A scripted fake of the Orca client, the real worktree of a feature start, the
commands of a completed plan and plan review, and the fixture feature's names.
The leading underscore keeps pytest from collecting this module.

A review report needs these sections, as `REVIEW` shows them: `## Findings`,
`## Verdict`, `## Simplicity result` whose first non-empty line is `Result:
pass` or `Result: fail`, and `## Confirmed finding decisions` with its table
header. `import_review` records a critic's report, and `own_feature` gives a
fixture feature its Lead.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from adlc import (
    control,
    driver_state,
    install,
    lead,
    orca_cli,
    policy,
    runtime_identity,
    startup,
    state,
    worker_observation,
    workflow_rules,
)

SLUG = "demo"
TITLE = "Demo feature"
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
    """The Orca client of a feature start, scripted per test."""

    executable = "/usr/bin/false"

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.terminals: dict[str, orca_cli.Terminal] = {}
        self.counters: dict[str, int] = {}
        # What each terminal shows, for the start's check of Orca's own shells.
        self.screens: dict[str, list[str]] = {}
        # The Linear issues `linear` reads, by key: each with its `state` and
        # its `relations`, in the shape `orca linear issue --json` answers.
        self.issues: dict[str, dict[str, Any]] = {}

    def _next(self, prefix: str) -> str:
        self.counters[prefix] = self.counters.get(prefix, 0) + 1
        return f"{prefix}_{self.counters[prefix]}"

    def terminal_create(
        self, text: str, title: str, *, worktree: str = "active"
    ) -> orca_cli.Terminal:
        terminal = orca_cli.Terminal(self._next("term"), title=title)
        self.calls.append(("terminal_create", text, title, worktree))
        self.terminals[terminal.handle] = terminal
        return terminal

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

    def worktree_create(
        self, name: str, *, linear_issue: str = "", base_branch: str = ""
    ) -> orca_cli.Worktree:
        """A new worktree with the two shells Orca opens with it: the Setup
        terminal, back at its prompt after the runner, and the fallback shell
        that started before the setup allowed `.envrc`."""
        self.calls.append(("worktree_create", name, linear_issue))
        path = f"/w/{name}"
        prompt = f"user@host {name} %"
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


#: The line a shell prints when it starts before the setup allowed `.envrc`.
BLOCKED = (
    "direnv: error {path}/.envrc is blocked. Run `direnv allow` to approve its content"
)


class StartOrca(FakeOrca):
    """A feature start in a real temporary repository and worktree."""

    def __init__(self, parent: Path, slug: str = "new-thing") -> None:
        super().__init__()
        self.slug = slug
        self.path = parent / slug
        self.source = parent / "start-repository"
        self.source.mkdir()
        _git(self.source, "init", "-q", "-b", "main")
        _git(self.source, "config", "user.name", "ADLC Test")
        _git(self.source, "config", "user.email", "adlc@example.invalid")
        _git(self.source, "commit", "-q", "--allow-empty", "-m", "start")
        origin = parent / "start-origin.git"
        _git(self.source, "init", "-q", "--bare", str(origin))
        _git(self.source, "remote", "add", "origin", str(origin))
        _git(self.source, "push", "-q", "origin", "main")
        _git(
            self.source,
            "symbolic-ref",
            "refs/remotes/origin/HEAD",
            "refs/remotes/origin/main",
        )
        self.created = False

    def worktree_list(self) -> tuple[orca_cli.ListedWorktree, ...]:
        self.calls.append(("worktree_list",))
        return (
            (orca_cli.ListedWorktree(str(self.path), self.slug, False),)
            if self.created
            else ()
        )

    def worktree_create(
        self, name: str, *, linear_issue: str = "", base_branch: str = ""
    ) -> orca_cli.Worktree:
        created = super().worktree_create(
            name, linear_issue=linear_issue, base_branch=base_branch
        )
        _git(
            self.source,
            "worktree",
            "add",
            "-q",
            "-b",
            name,
            str(self.path),
            base_branch or "origin/main",
        )
        # A Codex launch loads its hook definitions from the checkout.
        hooks = self.path / lead.CODEX_WORKER_HOOKS
        hooks.parent.mkdir(exist_ok=True)
        hooks.write_text(
            json.dumps(install._default_codex_worker_hooks(), indent=2) + "\n",
            encoding="utf-8",
        )
        self.created = True
        for handle, terminal in list(self.terminals.items()):
            if terminal.worktree_path == created.path:
                self.terminals[handle] = replace(terminal, worktree_path=str(self.path))
                self.screens[handle] = [
                    line.replace(created.path, str(self.path))
                    for line in self.screens[handle]
                ]
        return orca_cli.Worktree(f"repo1::{self.path}", str(self.path))

    def terminal_create(
        self, text: str, title: str, *, worktree: str = "active"
    ) -> orca_cli.Terminal:
        terminal = super().terminal_create(text, title, worktree=worktree)
        terminal = replace(terminal, worktree_path=str(self.path))
        self.terminals[terminal.handle] = terminal
        return terminal


def start_fixture(fake: StartOrca, **options: Any) -> tuple[int, str]:
    out = io.StringIO()
    code = startup.start_feature(
        fake.source,
        fake.slug,
        orca=fake,
        out=out,
        sleep=lambda seconds: None,
        environment_ready=lambda path: True,
        **options,
    )
    return code, out.getvalue()


# --- the feature's Lead -------------------------------------------------------------

LEAD = {"tool": "claude-code", "model": "claude-opus-5-5", "effort": "high"}
ANTIGRAVITY_LEAD = {"tool": "antigravity", "model": "gemini-4-neon", "effort": "high"}


def lead_session(
    monkeypatch: pytest.MonkeyPatch, digest: str = "a" * 16, pid: int = 100
) -> None:
    """The process and session that call `./adlc` in a test are the Lead's."""
    monkeypatch.setattr(lead, "caller", lambda tool: (digest, pid, "start"))
    monkeypatch.setattr(
        worker_observation, "_processes", lambda: {pid: (1, "start", "agent")}
    )


#: `python -c` source that makes a child process the Lead of `lead_session`.
LEAD_CALLER = (
    "from adlc import lead; lead.caller = lambda tool: ('a' * 16, 100, 'start'); "
)
#: The same for a whole `adlc` command.
LEAD_PROCESS = (
    LEAD_CALLER + "from adlc.__main__ import main; raise SystemExit(main())"
)


def claim_lead(
    root: Path, slug: str = SLUG, selection: dict[str, str] | None = None
) -> None:
    """The Lead of `lead_session` claims the saved start through the real
    `lead.resume`; only the measured identity of its session is supplied."""
    path = root / "docs/features" / slug / driver_state.STATE_FILE
    selection = (
        selection or driver_state.DriverState.load(path, slug, str(root)).start["lead"]
    )
    provider = policy.load(root).provider_of(selection["tool"], selection["model"])
    identity = runtime_identity.RuntimeIdentity(
        selection["model"], provider, selection["effort"]
    )
    with pytest.MonkeyPatch.context() as measured:
        measured.setattr(
            runtime_identity,
            "resolve",
            lambda *a, **kw: runtime_identity.Resolved(identity, "measured"),
        )
        measured.setattr(
            runtime_identity, "_measured", lambda *a, **kw: (identity, provider, True)
        )
        lead.resume(root, slug)


def save_start(root: Path, slug: str = SLUG, **start: Any) -> None:
    """Save the start request of a feature without an Orca start."""
    saved = driver_state.DriverState(slug=slug, worktree=str(root))
    saved.start = {
        "execution_mode": "lead",
        "lead": LEAD,
        "title": TITLE,
        "base_commit": state.head(root),
        **start,
    }
    path = root / "docs/features" / slug / driver_state.STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    saved.save(path)


def own_feature(root: Path, slug: str = SLUG, **start: Any) -> None:
    """Save the start request of a feature, and claim it."""
    save_start(root, slug, **start)
    claim_lead(root, slug)


def replace_lead(
    monkeypatch: pytest.MonkeyPatch, root: Path, selection: dict[str, str]
) -> None:
    """The Lead's session ended, and the reserved replacement claims the feature."""
    ws = state.load(root, SLUG)
    lead.save_local(ws, {**lead.local(ws), "reservation": selection})
    lead_session(monkeypatch, "b" * 16, 101)
    claim_lead(root, selection=selection)


def move_lead(root: Path) -> None:
    """Make `root`, a copy of a fixture checkout, the checkout of its Leads:
    the writer proof and the local state name the checkout by its path."""
    copied = lead.control_path(state.load(root, SLUG)).parent
    [built] = copied.parent.iterdir()
    built.rename(copied)
    for path in root.glob(f"docs/features/*/{driver_state.STATE_FILE}"):
        saved = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**saved, "worktree": str(root)}), encoding="utf-8")


def import_review(
    root: Path,
    stage: str,
    text: str = "",
    *,
    tool: str = "codex",
    model: str = "",
    effort: str = "",
    report: str = "",
    slug: str = SLUG,
) -> dict[str, Any]:
    """Open `stage` and import its critic's report through the import functions
    that `child accept` calls, without the critic's process or its checks. Returns the review entry."""
    from adlc import affected, brief, documents, review_import

    ws = state.load(root, slug)
    phases = brief.resolve_target(ws, stage, "").phases
    _, usual_model, _, usual_effort = IDENTITY[tool]
    model = model or usual_model
    identity = runtime_identity.RuntimeIdentity(
        model, policy.load(root).provider_of(tool, model), effort or usual_effort
    )
    control.start(ws, stage, tool, state.now(), phases, identity=identity)
    state.save(ws)
    report = report or documents.review_path(
        ws.state, slug, stage, phases, workspace_prefix=ws.prefix
    )
    _write(root, report, text or REVIEW)
    text = (root / report).read_text(encoding="utf-8")
    child = {
        "request_id": f"fixture-{state.next_seq(ws.state)}",
        "stage": stage,
        "phases": list(phases),
        "report": report,
        "input_sha": state.head(root),
    }
    result = {
        "reviewed_tree": affected.tree_hash(root, slug),
        "report_digest": hashlib.sha256(text.encode()).hexdigest(),
    }
    imported = review_import.review_entry(ws, child, result, text)
    token = lead._accepting.set(child["request_id"])
    try:
        control.finish(
            ws,
            state.now(),
            tool=tool,
            model=identity.model,
            provider=identity.provider,
            effort=identity.effort,
            verdict=imported["verdict"],
            imported_review=imported,
            notes="Imported the bound child review.",
            phases=phases,
            review=report,
            declared=(
                {"threat_model": f"{ws.prefix}/threat-model.md"}
                if stage == "plan-security-review"
                else None
            ),
        )
        state.save(ws)
    finally:
        lead._accepting.reset(token)
    return ws.state["history"][-1]


# --- completed stages ---------------------------------------------------------------


def complete_plan(root: Path, *, tool: str) -> None:
    assert _adlc(root, "begin", "plan", SLUG, "--tool", tool) == 0
    plan = f"docs/features/{SLUG}/plan.md"
    _write(root, plan, PLAN)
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
            f"plan={plan}",
        )
        == 0
    )
    assert _adlc(root, "commit", SLUG, "--message", "plan(demo): planned") == 0


def complete_review(root: Path, *, tool: str) -> None:
    import_review(root, "plan-review", tool=tool)
    assert _adlc(root, "commit", SLUG, "--message", "plan-review(demo): approved") == 0
