"""`./adlc merge`: propose a closed feature's delivery, then check and execute it.

One explicit merge answer authorizes delivery of the reviewed feature to
its named repository and branch. In an attended delivery the command records
the proposal before any merge check, so the operator answers once; with `go`
saved, the same command runs the merge check and delivers a passed candidate
with no other question. While the answer waited, another feature could merge,
and a check made before the question then ran again and was asked again: one
delivery needed four checks and two answers in 1 hour 57 minutes. A merge
check with a failed case or a failed check ends the saved answer, because the
operator did not have that information at the answer; an interruption with
no failure keeps it.

A local Git ref records that answer and exact generated-commit proofs outside
the tested tree. Preparation and execution refresh target advances within one
shared three-candidate budget; only exact current candidates with complete
final short checks reach writes. Candidate code owns work after a merge. Git
and Linear decide which writes remain after partial success, and uncertain
responses are read back first.

No checkout of the selected target branch is read or written before the push: the
operator's primary checkout holds unrelated work, and an untracked file there
once stopped a delivery for eighteen minutes. The merge commit needs no
working tree, because the candidate already holds the target, so its tree is
the merge result that the delivery check tested. After the push, the local
selected target branch is fast-forwarded only where Git can do that without changing
an uncommitted file; otherwise the command reports that it lags.

No path here force-pushes, archives, or removes a workspace: a forced push
rewrites history other checkouts hold, and archive and removal are the
operator's own optional actions.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from adlc import (
    affected,
    clock,
    commit,
    config,
    delivery_hold,
    delivery_lease,
    execution,
    heavy_run,
    kpi,
    linear,
    orca_cli,
    policy,
    regression,
    stage_selection,
    state,
    stops,
    timeline,
    verify,
    workflow_rules,
    workspace,
)
from adlc.state import StateError, Workspace

# One local ref keeps answers and generated-commit proof outside the tested tree.
# Git object hashes detect altered records; they do not authenticate a shell user.
MAX_CANDIDATE_ATTEMPTS = 3
_RECORD_KEYS = {
    "version",
    "slug",
    "event",
    "proposal",
    "answer",
    "answered",
    "reason",
    "summary",
    #: The operator's `go --full-run`: the delivery starts the batch run of
    #: the pushed merge commit after `push-main`. It is saved with the answer,
    #: so a repeat after an interrupted merge check still starts the run.
    "full_run",
    "proofs",
    "intent",
    "invocation",
}
_WRITES = {"publish-branch", "merge", "push-main", "post-completion"}
#: The keys an answer sets, and a new proposal and the end of an answer reset.
_ANSWER_KEYS = ("answer", "answered", "reason", "summary", "full_run")


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _input_git(root: Path, content: str, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=root,
        input=content,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise StateError(
            f"git {args[0]} refused the delivery record",
            "preserve the local ref and repair the Git error",
        )
    return result.stdout.strip()


def _record_ref(ws: Workspace) -> str:
    ref = f"refs/adlc/delivery/{ws.slug}"
    if _git(ws.root, "check-ref-format", ref).returncode:
        raise StateError("invalid delivery ref", "correct the feature slug")
    return ref


def _empty_record(slug: str) -> dict[str, Any]:
    return dict(
        version=1,
        slug=slug,
        event="start",
        proposal=None,
        answer="pending",
        answered="",
        reason="",
        summary="",
        full_run=False,
        proofs=[],
        intent=None,
        invocation=None,
    )


def _object_name(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) in {40, 64}
        and all(char in "0123456789abcdef" for char in value)
    )


def _validate_record_transition(before: dict[str, Any], after: dict[str, Any]) -> None:
    if (
        set(after) - {"publication"} != _RECORD_KEYS
        or type(after["version"]) is not int
        or after["version"] != 1
        or after["slug"] != before["slug"]
    ):
        raise ValueError("unknown delivery record shape or feature")
    event = after["event"]
    allowed = {
        "invocation": {"invocation"},
        "round": {"invocation"},
        "proposal": {"proposal", *_ANSWER_KEYS},
        "answer": set(_ANSWER_KEYS),
        "intent": {"intent"},
        "seal": {"intent", "proofs", "invocation"},
        "end": {"proposal", *_ANSWER_KEYS},
        "publication": {"publication"},
    }
    if event not in allowed or any(
        before.get(key) != after.get(key)
        for key in (_RECORD_KEYS | {"publication"}) - allowed[event] - {"event"}
    ):
        raise ValueError("invalid delivery transition")
    publication = after.get("publication")
    if publication is not None:
        if not isinstance(publication, dict) or set(publication) != {
            "destination",
            "target_ref",
            "source_ref",
            "source",
            "target",
            "commit",
            "confirmed",
        }:
            raise ValueError("invalid publication identity")
        if (
            any(
                not _object_name(publication[key])
                for key in ("source", "target", "commit")
            )
            or type(publication["confirmed"]) is not bool
        ):
            raise ValueError("invalid publication commit")
        for key in ("target_ref", "source_ref"):
            workspace.validate_branch(publication[key])
        if (
            not isinstance(publication["destination"], str)
            or not publication["destination"]
        ):
            raise ValueError("invalid publication destination")
    if event == "publication":
        old = before.get("publication")
        if publication is None or (old and old["confirmed"] and publication != old):
            raise ValueError("confirmed publication cannot be replaced")
        if publication["confirmed"] and (
            not old or {**old, "confirmed": True} != publication
        ):
            raise ValueError("publication confirmation changes its identity")
    if type(after["full_run"]) is not bool or (
        after["full_run"] and after["answer"] != "go"
    ):
        raise ValueError("a full run belongs only to the answer go")
    if event in {"invocation", "round"}:
        inv = after["invocation"]
        if not isinstance(inv, dict) or set(inv) != {
            "id",
            "operation",
            "count",
            "pair",
        }:
            raise ValueError("invalid invocation")
        if (
            not isinstance(inv["id"], str)
            or not inv["id"]
            or inv["operation"] not in {"prepare", "execute"}
        ):
            raise ValueError("invalid invocation identity")
        if (
            type(inv["count"]) is not int
            or not 0 <= inv["count"] <= MAX_CANDIDATE_ATTEMPTS
        ):
            raise ValueError("invalid candidate count")
        if event == "invocation":
            if (
                inv["count"] != 0
                or inv["pair"] != []
                or inv["id"] == (before["invocation"] or {}).get("id")
            ):
                raise ValueError("invalid invocation start")
        else:
            old = before["invocation"]
            if (
                not old
                or inv["id"] != old["id"]
                or inv["operation"] != old["operation"]
                or inv["count"] != old["count"] + 1
            ):
                raise ValueError("candidate budget reset")
            if (
                not isinstance(inv["pair"], list)
                or len(inv["pair"]) != 2
                or not all(isinstance(s, str) and s for s in inv["pair"])
            ):
                raise ValueError("invalid candidate pair")
    elif event == "proposal":
        p = after["proposal"]
        if not isinstance(p, dict) or set(p) != {
            "id",
            "scope",
            "source",
            "tree",
            "target",
            "writes",
            "failure",
            "presentation",
        }:
            raise ValueError("invalid proposal")
        if not isinstance(p["scope"], dict) or set(p["scope"]) != {
            "feature",
            "source_ref",
            "base",
            "close",
            "repository",
            "fetch",
            "push",
            "target_ref",
            "task",
            "policy",
        }:
            raise ValueError("invalid approval scope")
        if (
            not isinstance(p["writes"], list)
            or not p["writes"]
            or not set(p["writes"]) <= _WRITES
        ):
            raise ValueError("invalid authorized writes")
        if (
            not isinstance(p["presentation"], dict)
            or p["presentation"].get("problems")
            or p["presentation"].get("conflicts")
            or not p["presentation"].get("eligible")
        ):
            raise ValueError("ineligible proposal")
        if set(p["presentation"]) != {
            *(f.name for f in fields(Prepared)),
            "eligible",
            "delivered",
            "operation",
        } or any(not _object_name(p[key]) for key in ("source", "tree", "target")):
            raise ValueError("invalid concrete presentation or anchor")
        if (
            p["presentation"]["source"] != p["source"]
            or p["presentation"]["target"] != p["target"]
            or p["presentation"]["remaining"] != p["writes"]
        ):
            raise ValueError("proposal differs from its presentation")
        if p["id"] != _digest({k: v for k, v in p.items() if k != "id"}):
            raise ValueError("changed proposal payload")
        if (after["answer"], after["answered"], after["reason"], after["summary"]) != (
            "pending",
            "",
            "",
            "",
        ):
            raise ValueError("proposal granted approval")
    elif event == "answer":
        if (
            not before["proposal"]
            or after["answer"] not in {"go", "stop"}
            or not isinstance(after["answered"], str)
            or not after["answered"]
        ):
            raise ValueError("answer without proposal")
        if after["answer"] == "go" and (not after["summary"] or after["reason"]):
            raise ValueError("approval lacks completion summary")
        if after["answer"] == "stop" and (
            not after["reason"] or after["summary"] != before["summary"]
        ):
            raise ValueError("stop lacks reason")
    elif event == "end":
        if (
            not before["proposal"]
            or after["proposal"] is not None
            or (after["answer"], after["answered"], after["reason"], after["summary"])
            != ("pending", "", "", "")
        ):
            raise ValueError("invalid end of the delivery answer")
    elif event == "intent":
        intent = after["intent"]
        if (
            before["intent"] is not None
            or not isinstance(intent, dict)
            or set(intent) != {"kind", "parent", "target", "tree"}
            or intent["kind"] not in {"target", "evidence"}
        ):
            raise ValueError("invalid generated-commit intent")
        if not all(_object_name(intent[key]) for key in ("parent", "target", "tree")):
            raise ValueError("incomplete generated-commit intent")
    elif event == "seal":
        intent = before["intent"]
        proofs = after["proofs"]
        if (
            not intent
            or after["intent"] is not None
            or not isinstance(proofs, list)
            or len(proofs) != len(before["proofs"]) + 1
            or proofs[:-1] != before["proofs"]
            or {k: v for k, v in proofs[-1].items() if k != "commit"} != intent
        ):
            raise ValueError("changed generated-commit proof")
        if set(proofs[-1]) != {*intent, "commit"} or not _object_name(
            proofs[-1]["commit"]
        ):
            raise ValueError("invalid generated commit identity")
        old = before["invocation"]
        new = after["invocation"]
        if old is None and new is not None:
            raise ValueError("seal created an invocation")
        if old is not None and new != {
            **old,
            "pair": [proofs[-1]["commit"], intent["target"]],
        }:
            raise ValueError("seal reset candidate budget")


def _read_git_objects(root: Path, names: list[str]) -> dict[str, tuple[str, bytes]]:
    result = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=root,
        input=("\n".join(names) + "\n").encode(),
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise ValueError("unreadable delivery objects")
    data = result.stdout
    objects: dict[str, tuple[str, bytes]] = {}
    for expected in names:
        header, separator, data = data.partition(b"\n")
        parts = header.decode("ascii").split()
        if not separator or len(parts) != 3 or parts[0] != expected:
            raise ValueError("missing delivery object")
        name, kind, size = parts
        count = int(size)
        body, data = data[:count], data[count:]
        if len(body) != count or not data.startswith(b"\n"):
            raise ValueError("truncated delivery object")
        data = data[1:]
        raw = kind.encode() + b" " + str(count).encode() + b"\0" + body
        digest = (
            hashlib.sha1(raw, usedforsecurity=False).hexdigest()
            if len(name) == 40
            else hashlib.sha256(raw).hexdigest()
        )
        if digest != name:
            raise ValueError("corrupt delivery object")
        objects[name] = (kind, body)
    if data:
        raise ValueError("extra delivery object content")
    return objects


def _read_record(ws: Workspace) -> tuple[str, dict[str, Any]]:
    head = _rev(ws.root, _record_ref(ws))
    if not head:
        return "", _empty_record(ws.slug)
    try:
        listed = _git(
            ws.root,
            "rev-list",
            "--objects",
            "--no-object-names",
            "--first-parent",
            head,
        )
        if listed.returncode:
            raise ValueError("unreadable record ancestry")
        # Listing this head's objects lets one batch read commits, trees and blobs.
        objects = _read_git_objects(ws.root, listed.stdout.splitlines())
        names = [name for name, (kind, _) in objects.items() if kind == "commit"]
        trees: list[str] = []
        for index, name in enumerate(names):
            _, body = objects[name]
            headers = body.split(b"\n\n", 1)[0].decode().splitlines()
            parents = [line[7:] for line in headers if line.startswith("parent ")]
            if parents != names[index + 1 : index + 2]:
                raise ValueError("record parent chain changed")
            tree = [line[5:] for line in headers if line.startswith("tree ")]
            if len(tree) != 1:
                raise ValueError("invalid record tree")
            trees.append(tree[0])
        blobs: list[str] = []
        for tree in trees:
            kind, body = objects[tree]
            prefix = b"100644 delivery.json\0"
            if (
                kind != "tree"
                or not body.startswith(prefix)
                or len(body) != len(prefix) + len(head) // 2
            ):
                raise ValueError("record tree is not one regular delivery.json")
            blobs.append(body[len(prefix) :].hex())
        chain = []
        for blob in blobs:
            kind, content = objects[blob]
            if kind != "blob":
                raise ValueError("record file is not a blob")
            record = json.loads(content)
            if not isinstance(record, dict):
                raise ValueError("invalid record")
            chain.append(record)
        previous = _empty_record(ws.slug)
        if (
            not chain
            or type(chain[-1].get("version")) is not int
            or chain[-1] != previous
        ):
            raise ValueError("record has no writer start")
        for record in reversed(chain[:-1]):
            _validate_record_transition(previous, record)
            previous = record
        return head, previous
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        UnicodeError,
    ) as error:
        raise StateError(
            f"invalid local delivery record: {error}",
            f"preserve {_record_ref(ws)} and repair its invalid transition before preparing again; it can hold publication proof",
        ) from None


def _save_record(
    ws: Workspace, event: str, *, expected: str = "", **changes: Any
) -> dict[str, Any]:
    old, before = _read_record(ws)
    if expected and old != expected:
        raise StateError(
            "the delivery answer changed concurrently",
            "read the current proposal and answer before retrying",
        )
    if not old:
        old = _write_record(ws, "", before)
    after = {**before, **changes, "event": event}
    try:
        _validate_record_transition(before, after)
    except (ValueError, TypeError, KeyError) as error:
        raise StateError(
            f"invalid delivery transition: {error}", "repair the delivery writer"
        ) from None
    _write_record(ws, old, after)
    return after


def _write_record(ws: Workspace, old: str, record: dict[str, Any]) -> str:
    blob = _input_git(
        ws.root,
        json.dumps(record, sort_keys=True) + "\n",
        "hash-object",
        "-w",
        "--stdin",
    )
    tree = _input_git(ws.root, f"100644 blob {blob}\tdelivery.json\n", "mktree")
    args = ["commit-tree", tree, "-m", "Record local delivery transition"]
    if old:
        args += ["-p", old]
    created = _git(ws.root, *args)
    if created.returncode:
        raise StateError(
            "cannot write delivery record", "repair Git identity and retry"
        )
    head = created.stdout.strip()
    moved = _git(ws.root, "update-ref", _record_ref(ws), head, old or "0" * len(head))
    if moved.returncode:
        raise StateError(
            "the delivery answer changed concurrently",
            "read the current answer before retrying; no write was authorized",
        )
    return head


def _destination(root: Path) -> str:
    result = _git(root, "remote", "get-url", "--push", "origin")
    if result.returncode:
        return "unreadable origin push destination"
    value = result.stdout.strip()
    parsed = urlsplit(value)
    if parsed.scheme and parsed.hostname:
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{parsed.hostname}{port}{parsed.path}"
    # SCP-style SSH destinations carry the user before @; neither a user nor
    # a URL query belongs in the presentation stored with the proposal.
    return value.rsplit("@", 1)[-1].split("?", 1)[0].split("#", 1)[0]


def _scope(ws: Workspace, prepared: Prepared) -> dict[str, Any]:
    fetch = _git(ws.root, "remote", "get-url", "--all", "origin")
    push = _git(ws.root, "remote", "get-url", "--push", "--all", "origin")
    common = _git(ws.root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if fetch.returncode or push.returncode or common.returncode:
        raise StateError(
            "the delivery destination is unreadable", "repair origin before delivery"
        )
    return dict(
        feature=ws.slug,
        source_ref=prepared.source_ref,
        base=ws.state.get("base_commit"),
        close=_digest(execution.close_entry(ws.state)),
        repository=str(Path(common.stdout.strip()).resolve()),
        fetch=_digest(fetch.stdout),
        push=_digest(push.stdout),
        target_ref=prepared.target_ref,
        task=ws.state.get("task"),
        # The candidate applies its current regression settings independently
        # of the operator's approval to publish the feature.
        policy=_digest(
            [
                asdict(
                    stops.effective(
                        ws.state,
                        root=ws.root,
                        destination=prepared.target_ref,
                        source=prepared.source_ref,
                    )
                ),
                list(config.load_config(ws.root).protected_branches),
            ]
        ),
    )


def _commit_shape(root: Path, sha: str) -> tuple[str, list[str]]:
    result = _git(root, "show", "-s", "--format=%T %P", sha)
    values = result.stdout.strip().split()
    if result.returncode or not values:
        raise StateError(
            "generated commit is unreadable", "fetch its objects and retry"
        )
    return values[0], values[1:]


def _merge_tree(root: Path, source: str, target: str) -> str:
    result = _git(root, "merge-tree", "--write-tree", source, target)
    if result.returncode:
        raise StateError(
            "the candidate merge conflicts or cannot be proved",
            "resolve through the feature review before a new delivery decision",
        )
    return result.stdout.splitlines()[0].strip()


def _derivation(ws: Workspace, prepared: Prepared, record: dict[str, Any]) -> str:
    proposal = record["proposal"]
    if not _is_ancestor(ws.root, proposal["target"], prepared.target):
        return "the target history no longer descends from the approved target"
    proofs = {p["commit"]: p for p in record["proofs"]}
    current = prepared.source
    observed: list[str] = []
    while current != proposal["source"]:
        proof = proofs.get(current)
        if not proof:
            return "the feature contains an unproved author or generated commit"
        tree, parents = _commit_shape(ws.root, current)
        expected = [proof["parent"]] + (
            [proof["target"]] if proof["kind"] == "target" else []
        )
        if tree != proof["tree"] or parents != expected:
            return "generated commit parents or complete tree changed"
        if proof["kind"] == "target":
            if tree != _merge_tree(ws.root, proof["parent"], proof["target"]):
                return "the target merge contains hand edits"
            observed.append(proof["target"])
        current = proof["parent"]
    tree = _rev(ws.root, f"{current}^{{tree}}")
    if not tree:
        raise StateError(
            "the approved source tree is unreadable",
            "fetch its objects and retry; the saved answer remains",
        )
    if tree != proposal["tree"]:
        return "the approved source tree changed"
    last = proposal["target"]
    for target in reversed(observed):
        if not _is_ancestor(ws.root, last, target):
            return "an observed target history was rewritten"
        last = target
    if not _is_ancestor(ws.root, last, prepared.target):
        return "the current target rewrites an observed target"
    return ""


def _applicability(ws: Workspace, prepared: Prepared, record: dict[str, Any]) -> str:
    p = record["proposal"]
    if p["scope"] != _scope(ws, prepared):
        return "the feature, repository, destination, completion target, or delivery policy changed"
    if not set(prepared.remaining) <= {*p["writes"], "publish-branch"}:
        return "the delivery needs an unapproved write"
    if prepared.open_failure and prepared.open_failure != p["failure"]:
        return "a regression failure is open at a different tested commit"
    return _derivation(ws, prepared, record)


def approval_status(
    ws: Workspace, prepared: Prepared, *, ignore_invalid: bool = False
) -> Prepared:
    try:
        _, record = _read_record(ws)
    except StateError:
        if not ignore_invalid:
            raise
        record = _empty_record(ws.slug)
    if not record["proposal"]:
        status, reason = "absent", "no concrete delivery answer is recorded"
    elif record["answer"] == "stop":
        status, reason = "suspended", record["reason"]
    else:
        reason = _applicability(ws, prepared, record)
        status = (
            "no longer applicable"
            if reason
            else ("valid for this refresh" if record["answer"] == "go" else "pending")
        )
        reason = reason or (
            "the saved explicit answer covers this candidate"
            if record["answer"] == "go"
            else "the operator has not approved this proposal"
        )
    return replace(
        prepared,
        approval=status,
        approval_reason=reason,
        proposal=(record["proposal"] or {}).get("id", ""),
        completion_summary=record["summary"],
        acknowledged_failure=(record["proposal"] or {}).get("failure", ""),
        attempts=(record["invocation"] or {}).get("count", 0),
    )


def _propose(ws: Workspace, prepared: Prepared) -> Prepared:
    prepared = approval_status(ws, prepared)
    if (
        prepared.unattended
        or not prepared.eligible
        or prepared.approval in {"valid for this refresh", "pending"}
    ):
        return prepared
    if prepared.approval == "suspended":
        _, saved = _read_record(ws)
        if not _applicability(ws, prepared, saved):
            return prepared
    proposal = dict(
        scope=_scope(ws, prepared),
        source=prepared.source,
        tree=_rev(ws.root, f"{prepared.source}^{{tree}}"),
        target=prepared.target,
        writes=list(prepared.remaining),
        failure=prepared.open_failure,
        presentation=json.loads(prepared.as_json()),
    )
    proposal["id"] = _digest(proposal)
    _save_record(
        ws,
        "proposal",
        proposal=proposal,
        answer="pending",
        answered="",
        reason="",
        summary="",
        full_run=False,
    )
    return approval_status(ws, prepared)


def answer(
    ws: Workspace,
    *,
    prepared: str,
    answer: str,
    summary: str,
    reason: str,
    full_run: bool = False,
) -> list[str]:
    """Only this command records the operator's explicit delivery answer.

    `full_run` is the answer "merge, then start the full run": the delivery
    starts the batch run of the pushed merge commit (`execute`).
    """
    if full_run and answer != "go":
        raise StateError(
            "--full-run belongs to the answer go: only a merge starts the full run",
            "record --answer go --full-run, or the answer without --full-run",
        )
    record_head, record = _read_record(ws)
    proposal = record["proposal"]
    if not proposal or proposal["id"] != prepared:
        raise StateError(
            "stale or foreign prepared proposal",
            f"run `./adlc merge {ws.slug}` and answer its concrete proposal",
        )
    if answer == "go":
        current = _delivery(ws, _resolve(ws).prepared)
        problem = _applicability(ws, current, record)
        if problem or not current.eligible:
            raise StateError(
                problem or "the prepared delivery is no longer eligible",
                f"run `./adlc merge {ws.slug}` before answering",
            )
    if answer == "explain":
        return ["Explain — keep pending: no approval was granted or restored"]
    if answer == "go" and not summary.strip():
        raise StateError(
            "go requires the final completion summary",
            "pass --summary with the operator's delivery answer",
            "merge",
        )
    if answer == "stop" and not reason.strip():
        raise StateError("stop requires the operator's reason", "pass --reason")
    linear.refuse_secret_shaped(summary, "--summary")
    linear.refuse_secret_shaped(reason, "--reason")
    _save_record(
        ws,
        "answer",
        expected=record_head,
        answer=answer,
        answered=state.now(),
        reason=reason.strip() if answer == "stop" else "",
        summary=summary.strip() if answer == "go" else record["summary"],
        full_run=full_run,
    )
    return [
        f"delivery answer recorded: {answer}"
        + (" with the full run after the push" if full_run else "")
        + f"; proposal {prepared}"
    ]


def _check_failed(report: verify.Report) -> bool:
    """Whether a merge check that this command executed has a failed case or
    a failed check, which is information the operator did not have at the
    answer.

    A reused run, and a case retained from an earlier run, add nothing new: a
    case that passed only on its retry keeps its first `failed` outcome, and
    each later run that reuses or retains it would end each new answer, so
    the delivery could never merge. A failed static check leaves the run
    `incomplete` with no case, so the checks are read too; an interrupted
    check is no failure.
    """
    return report.reused_from is None and (
        report.final_result == "failed"
        or any(
            not case.get("retained")
            for _, _, case in verify.failed_cases(report.suites)
        )
        or any(
            not check.passed and not check.skipped and check.stopped is None
            for check in report.checks
            if check.name not in ("tests", "collection")
        )
    )


def _end_answer(ws: Workspace) -> bool:
    """Remove the saved proposal and its answer, so the next delivery needs a
    new answer on a new proposal; whether a proposal was saved."""
    head, record = _read_record(ws)
    if not record["proposal"]:
        return False
    _save_record(
        ws,
        "end",
        expected=head,
        proposal=None,
        answer="pending",
        answered="",
        reason="",
        summary="",
        full_run=False,
    )
    return True


def _invocation(ws: Workspace, continuation: str, operation: str) -> str:
    _, record = _read_record(ws)
    if continuation:
        inv = record["invocation"]
        if (
            not inv
            or inv["id"] != continuation
            or inv["operation"] != operation
            or not inv["count"]
        ):
            raise StateError(
                "invalid delivery continuation",
                "restart the outer merge command; its saved approval remains",
            )
        return continuation
    identity = uuid.uuid4().hex
    _save_record(
        ws,
        "invocation",
        invocation=dict(id=identity, operation=operation, count=0, pair=[]),
    )
    return identity


def _count_candidate_round(ws: Workspace, prepared: Prepared, invocation: str) -> bool:
    _, record = _read_record(ws)
    inv = record["invocation"]
    if not inv or inv["id"] != invocation:
        raise StateError(
            "another outer command replaced this delivery invocation",
            "read the active delivery before retrying; the saved answer remains",
        )
    pair = [prepared.source, prepared.target]
    if inv["pair"] == pair:
        return True
    if inv["count"] >= MAX_CANDIDATE_ATTEMPTS:
        return False
    _save_record(
        ws, "round", invocation={**inv, "count": inv["count"] + 1, "pair": pair}
    )
    return True


def _record_generated_intent(
    ws: Workspace, *, kind: str, parent: str, target: str, tree: str
) -> None:
    _save_record(
        ws, "intent", intent=dict(kind=kind, parent=parent, target=target, tree=tree)
    )


def _prove_generated_commit(ws: Workspace, source: str) -> None:
    _, record = _read_record(ws)
    intent = record["intent"]
    tree, parents = _commit_shape(ws.root, source)
    expected = [intent["parent"]] + (
        [intent["target"]] if intent["kind"] == "target" else []
    )
    if tree != intent["tree"] or parents != expected:
        raise StateError(
            "generated commit differs from its recorded complete tree or parents",
            "preserve the work; repair the proof before delivery",
        )
    inv = record["invocation"]
    _save_record(
        ws,
        "seal",
        intent=None,
        proofs=[*record["proofs"], {**intent, "commit": source}],
        invocation={**inv, "pair": [source, intent["target"]]} if inv else None,
    )


def has_built_candidate(
    root: Path, slug: str, *, attempt_counted: bool = False
) -> bool:
    """Whether `root` holds a built merge candidate or unfinished intent for `slug`."""
    if attempt_counted:
        return True
    try:
        _, record = _read_record(
            Workspace(root=root, slug=slug, path=root, state={})
        )
        if record.get("intent") is not None:
            return True
        head = _rev(root, "HEAD")
        if not head:
            return False
        for proof in record.get("proofs") or ():
            if proof.get("kind") != "target":
                continue
            try:
                if _is_ancestor(root, proof["commit"], head):
                    return True
            except Exception:
                continue
    except Exception:
        return False
    return False


def _recover_generated_commit(ws: Workspace) -> str:
    _, record = _read_record(ws)
    intent = record["intent"]
    if not intent:
        return ""
    built = ""
    source_ref = workspace.feature_branch(ws.root, ws.slug, ws.state)
    source = _rev(ws.root, f"refs/heads/{source_ref}")
    if source == intent["parent"]:
        checkout_name = _worktrees(ws.root).get(f"refs/heads/{source_ref}")
        if not checkout_name:
            raise StateError(
                "unfinished generated commit has no feature checkout",
                "restore its checkout before retrying",
            )
        checkout = Path(checkout_name)
        if intent["kind"] == "target" and not _checkout_problems(
            checkout, "the feature checkout"
        ):
            if _merge_tree(checkout, source, intent["target"]) != intent["tree"]:
                raise StateError(
                    "unfinished merge intent differs from Git's result",
                    "preserve the intent and repair its proof",
                )
            _merge_target(checkout, intent["target"], "the recorded target")
            built = source
        elif intent["kind"] == "evidence":
            rows = _git(
                checkout,
                "diff-tree",
                "--no-commit-id",
                "--name-status",
                "-r",
                source,
                intent["tree"],
            ).stdout.splitlines()
            paths: list[str] = []
            outputs: dict[str, str | None] = {}
            for row in rows:
                status, _, path = row.partition("\t")
                if not path:
                    continue
                paths.append(path)
                outputs[path] = (
                    None
                    if status == "D"
                    else _git(checkout, "show", f"{intent['tree']}:{path}").stdout
                )
            if _evidence_tree(checkout, source, outputs) != intent["tree"]:
                raise StateError(
                    "unsealed evidence differs from its intent",
                    "preserve the output and repair its proof",
                )
            commit.commit_paths(
                checkout,
                paths,
                f"verify({ws.slug}): finish recorded delivery evidence",
                trailers=commit.feature_trailers(ws, paths),
            )
        else:
            raise StateError(
                "a generated commit has unsealed output",
                "preserve unknown changes and repair the exact recorded commit",
            )
        source = _rev(ws.root, f"refs/heads/{source_ref}")
    _prove_generated_commit(ws, source)
    return built


def _evidence_tree(
    checkout: Path, parent: str, outputs: Mapping[str, str | None]
) -> str:
    # A temporary index proves the entire delta, including modes and deletions,
    # without changing a user's real index or staging unknown work.
    with tempfile.TemporaryDirectory(prefix="adlc-evidence-") as directory:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index")}

        def run(*args: str) -> str:
            result = subprocess.run(
                ["git", *args],
                cwd=checkout,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode:
                raise StateError(
                    "cannot prove the evidence tree",
                    "preserve the output and repair Git",
                )
            return result.stdout.strip()

        run("read-tree", parent)
        for path, text in outputs.items():
            if text is None:
                if (checkout / path).exists() or (checkout / path).is_symlink():
                    raise StateError(
                        "generated evidence deletion left the file on disk",
                        "preserve the edit and repair the evidence",
                    )
                run("update-index", "--force-remove", "--", path)
                continue
            blob = _input_git(checkout, text, "hash-object", "-w", "--stdin")
            prior = _git(checkout, "ls-tree", parent, "--", path).stdout
            mode = prior.split()[0] if prior else "100644"
            if (
                mode != "100644"
                or (checkout / path).is_symlink()
                or (checkout / path).stat().st_mode & 0o111
                or (checkout / path).read_text(encoding="utf-8") != text
            ):
                raise StateError(
                    "generated evidence content or mode changed",
                    "preserve the edit and repair the evidence",
                )
            run("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
        expected = run("write-tree")
        run("read-tree", parent)
        run("add", "-A")
        if run("write-tree") != expected:
            raise StateError(
                "the complete candidate delta contains unowned changes",
                "preserve the changes and review them before a new delivery decision",
            )
        return expected


@dataclass(frozen=True)
class Prepared:
    """One prepared delivery: what would be merged and pushed, where, what
    remains of it, and whether it may run."""

    source_ref: str
    source: str
    target_ref: str
    #: `origin/<target_ref>` as this prepare fetched it; empty when origin
    #: cannot be read or has no such branch, which is then a problem.
    target: str
    conflicts: tuple[str, ...] = ()
    verification: str = ""
    problems: tuple[str, ...] = ()
    #: The source is an ancestor of the target: origin's selected target branch holds
    #: the feature.
    already_merged: bool = False
    #: `origin/<feature branch>` as fetched; empty when origin has no such
    #: branch or cannot be read.
    remote_source: str = ""
    #: The local selected target branch's commits origin lacks: no write publishes
    #: them, and they are not part of the delivery.
    unpushed: int = 0
    #: The delivery writes still to do, in execution order, from
    #: `publish-branch`, `merge`, `push-main`, and `post-completion`.
    remaining: tuple[str, ...] = ()
    #: What the linked issue shows of the completion; empty when unlinked.
    completion: str = ""
    #: How this prepare built the candidate and how to undo it, when it did.
    candidate: str = ""
    #: The evidence block of a verification run this prepare executed.
    evidence: str = ""
    #: The stops entry approves no merge: an eligible delivery runs without
    #: the operator's answer.
    unattended: bool = False
    #: Origin's batch regression state at the target, as printed; empty when
    #: no merge remains or the target is unknown.
    regression: str = ""
    #: The commit of the open regression failure at the target, or empty: the
    #: failure state the merge approval acknowledges.
    open_failure: str = ""
    #: The reminder of a due batch run at the target (`regression.reminder`),
    #: or empty. It starts nothing and stops nothing: the operator decides.
    reminder: str = ""

    approval: str = "absent"
    approval_reason: str = ""
    proposal: str = ""
    attempts: int = 0
    retryable: bool = False
    retry_command: str = ""
    destination: str = ""
    completion_summary: str = ""
    acknowledged_failure: str = ""
    continuation: str = ""

    @property
    def eligible(self) -> bool:
        return not self.problems and not self.conflicts and bool(self.remaining)

    @property
    def delivered(self) -> bool:
        return not self.remaining

    @property
    def operation(self) -> str:
        """The remaining writes, as the commands that perform them."""
        source, target = self.source[:12], self.target[:12]
        commands = {
            "publish-branch": f"git push origin {source}:refs/heads/{self.source_ref}",
            "merge": f"git commit-tree {source}^{{tree}} -p {target} -p {source} "
            f"-m 'Merge {self.source_ref}'",
            "push-main": "git push origin <the merge commit>:refs/heads/"
            f"{self.target_ref}",
            "post-completion": "post the completion on the linked issue and "
            "complete it",
        }
        return "; then ".join(commands[write] for write in self.remaining)

    def lines(self) -> list[str]:
        if not self.remote_source:
            published = "absent"
        elif "publish-branch" in self.remaining:
            published = f"{self.remote_source}, does not hold the source"
        else:
            published = f"{self.remote_source}, holds the source"
        lines = [
            f"approval: {self.approval}: {self.approval_reason}",
            f"destination: {self.destination}",
            f"candidate attempts: {self.attempts}/{MAX_CANDIDATE_ATTEMPTS}",
            f"source: {self.source_ref} at {self.source}",
            f"target: origin/{self.target_ref} at {self.target or 'unknown'}",
            f"origin/{self.source_ref}: {published}",
            f"{self.target_ref} has {self.unpushed} commit(s) origin lacks; they are "
            "not part of the delivery",
        ]
        if self.candidate:
            lines.append(f"candidate: {self.candidate}")
        lines += [
            "conflicts: " + (", ".join(self.conflicts) if self.conflicts else "none"),
            f"verification: {self.verification}",
        ]
        if self.regression:
            lines.append(f"regression: {self.regression}")
        if self.reminder:
            lines.append(f"reminder: {self.reminder}")
        if self.evidence:
            lines += ["", self.evidence, ""]
        if self.completion:
            lines.append(f"Linear: {self.completion}")
        if self.already_merged:
            lines.append(
                f"already merged: the source is an ancestor of origin/{self.target_ref}"
            )
        lines += [f"problem: {problem}" for problem in self.problems]
        lines.append(
            "remaining: " + ", ".join(self.remaining)
            if self.remaining
            else "delivered: nothing remains"
        )
        if self.retryable:
            lines.append(
                f"retryable: run `./adlc merge {self.source_ref.removeprefix('feature/')}`; the saved approval remains"
            )
        if self.eligible:
            slug = self.source_ref.removeprefix("feature/")
            lines.append(f"proposed: {self.operation}")
            if not self.unattended and self.approval != "valid for this refresh":
                lines.append(
                    f"record answer: ./adlc approve {slug} --object merge --prepared {self.proposal} --answer go --summary '<delivery summary>'"
                )
                lines.append(
                    "answers: go, "
                    + (
                        "go --full-run (merge, then start the full run after the push), "
                        if self.reminder
                        else ""
                    )
                    + "stop --reason '<operator reason>', explain (Explain — keep pending)"
                )
                lines.append(
                    f"after go: ./adlc merge {slug} runs the merge check and "
                    "delivers when it passes, with no other question"
                )
                return lines
            if self.unattended:
                lines.append(
                    "no-stops: the delivery runs without the operator's answer"
                )
            lines.append(
                f"execute: ./adlc merge {slug} "
                f"--execute --source {self.source} --target {self.target} "
                f"--open-failure {(self.acknowledged_failure if self.approval == 'valid for this refresh' else self.open_failure) or 'none'} "
                + "--summary "
                + (
                    shlex.quote(self.completion_summary)
                    if self.completion_summary
                    else "'<two to four sentences, with the feedback decisions>'"
                )
            )
        return lines

    def as_json(self) -> str:
        body = asdict(self)
        body["eligible"] = self.eligible
        body["delivered"] = self.delivered
        body["operation"] = self.operation
        return json.dumps(body)

    @classmethod
    def from_json(cls, text: str) -> Prepared:
        """The result `as_json` printed in another process; the derived keys
        are computed again here."""
        body = json.loads(text)
        names = {each.name for each in fields(cls)}
        return cls(
            **{
                key: tuple(value) if isinstance(value, list) else value
                for key, value in body.items()
                if key in names
            }
        )


@dataclass(frozen=True)
class Executed:
    merge_commit: str
    lines: list[str] = field(default_factory=list)
    retryable: bool = False
    attempts: int = 0
    retry_command: str = ""
    needs_refresh: bool = False
    pushed_commit: str = ""
    post_completion_pending: bool = False

    def to_dict(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "merge_commit": self.merge_commit,
            "lines": list(self.lines),
            "retryable": self.retryable,
            "attempts": self.attempts,
            "retry_command": self.retry_command,
        }
        if self.needs_refresh:
            body["needs_refresh"] = True
        if self.pushed_commit:
            body["pushed_commit"] = self.pushed_commit
        if self.post_completion_pending:
            body["post_completion_pending"] = True
        return body

    @classmethod
    def from_json(cls, text: str) -> Executed:
        body = json.loads(text)
        names = {each.name for each in fields(cls)}
        return cls(**{key: value for key, value in body.items() if key in names})


@dataclass(frozen=True)
class _Found:
    """The resolved commits and the feature checkout, before anything is
    written."""

    prepared: Prepared
    source_checkout: str


def _precheck_without_lock(
    ws: Workspace,
) -> tuple[_Found, Prepared, bool]:
    """Resolve and evaluate delivery readiness without acquiring `heavy_run`.

    Returns `(found, prepared, ready_to_lock)`. Attended proposals without a
    valid saved `go`, already-merged deliveries, and ineligible deliveries
    return `ready_to_lock=False` immediately without queueing.
    """
    found = _resolve(ws)
    result = found.prepared
    if result.already_merged:
        proposed = _propose(ws, _delivery(ws, replace(result, verification="not needed")))
        return found, proposed, False
    if result.problems or result.conflicts:
        return (
            found,
            _delivery(
                ws, replace(result, verification="not run: the merge is not ready")
            ),
            False,
        )
    if not found.source_checkout:
        return (
            found,
            _delivery(
                ws,
                replace(
                    result,
                    verification="not run: the merge is not ready",
                    problems=(
                        f"no checkout has {result.source_ref} checked out; the merge "
                        "candidate is built and verified there",
                    ),
                ),
            ),
            False,
        )
    # The merge question comes before the check and the lock: without a valid
    # answer, an attended delivery records its proposal and waits for nothing.
    asked = approval_status(ws, _delivery(ws, result))
    if not asked.unattended and asked.approval != "valid for this refresh":
        return (
            found,
            _propose(
                ws,
                replace(
                    asked,
                    verification=(
                        "not run: the merge check runs after the answer go"
                        if asked.eligible
                        else "not run: the merge is not ready"
                    ),
                ),
            ),
            False,
        )
    return found, asked, True


def _finalize_prepared(ws: Workspace, prepared: Prepared, invocation: str) -> Prepared:
    # The candidate already checked approval with its own loaded policy code.
    # The parent can no longer interpret files the target merge changed.
    if not prepared.candidate:
        prepared = approval_status(ws, prepared)
        if prepared.eligible and prepared.unattended:
            prepared = replace(prepared, completion_summary=_unattended_summary(ws))
    return replace(prepared, continuation=invocation)


def _expired_prepared(
    ws: Workspace, base: Prepared, error: heavy_run.AcquisitionExpired
) -> Prepared:
    return approval_status(
        ws,
        replace(
            base,
            verification=f"INCOMPLETE — {error}",
            problems=(*base.problems, str(error)),
            retryable=False,
        ),
    )


def _prepare_round_locked(
    ws: Workspace,
    found: _Found,
    asked: Prepared,
    invocation: str,
    *,
    rebuilt_before: str = "",
) -> Prepared:
    """Build and verify one candidate while `heavy_run` is already held."""
    result = found.prepared
    checkout = Path(found.source_checkout)
    if not _count_candidate_round(ws, result, invocation):
        return replace(
            asked,
            retryable=True,
            retry_command=f"./adlc merge {ws.slug}",
            problems=(
                "candidate attempts exhausted; retry the outer command with the saved approval",
            ),
        )
    before = result.source
    if not _is_ancestor(checkout, result.target, before):
        _record_generated_intent(
            ws,
            kind="target",
            parent=before,
            target=result.target,
            tree=_merge_tree(checkout, before, result.target),
        )
        _merge_target(checkout, result.target, result.target_ref)
        _prove_generated_commit(ws, _rev(checkout, "HEAD"))
        return replace(
            _prepare_in_candidate(checkout, ws.slug, before, invocation),
            candidate=f"merged {result.target_ref} into {result.source_ref}; "
            f"`git -C {checkout} reset --hard {before} && {checkout}/adlc sync` "
            "undoes it and restores the pre-candidate runtime when idle "
            "(or stages it until an active turn ends)",
        )
    if rebuilt_before:
        return replace(
            _prepare_in_candidate(checkout, ws.slug, rebuilt_before, invocation),
            candidate=f"recovered candidate in {result.source_ref}; "
            f"`git -C {checkout} reset --hard {rebuilt_before} && {checkout}/adlc sync` "
            "undoes it and restores the pre-candidate runtime when idle "
            "(or stages it until an active turn ends)",
        )
    invalid = _candidate_record_problems(checkout, ws.slug)
    if invalid:
        return _delivery(
            ws,
            replace(
                result,
                source=_rev(checkout, "HEAD"),
                verification="not run: the records of the merge candidate are invalid",
                problems=(
                    *(
                        f"invalid record in the merge candidate: {line}"
                        for line in invalid
                    ),
                    "correct each named record on the feature branch, commit, and "
                    f"run `./adlc merge {ws.slug}` again",
                    *_checkout_problems(checkout, "the feature checkout"),
                ),
            ),
        )
    records = workspace.relative_workspace_dir(checkout, ws.slug).as_posix()
    try:
        before_workspace = state.load(checkout, ws.slug)
        previous_runs = verify.delivery_inputs(before_workspace)
        report = _merge_run(checkout, ws.slug, result.target)
        recorded = report.seq is not None and report.seq not in {
            r["seq"] for r in previous_runs
        }
        problems: list[str] = []
        if (
            report.scope != "final"
            or report.final_result == "incomplete"
            or (
                report.final_result == "passed"
                and not verify.has_delivery_policy(
                    {"suites": report.suites, "test_group": report.test_group},
                    checkout,
                    slug=ws.slug,
                    target=result.target,
                )
            )
        ):
            problems.append(
                "the delivery check is incomplete — "
                + "; ".join(
                    _incomplete_causes(report)
                    or ["no complete case results were recorded for every suite"]
                )
                + "; "
                + verify.delivery_next_action(ws.slug, report.suites, report=report)
            )
        elif not report.passed:
            problems += _failed_delivery_problems(checkout, previous_runs, report)
        elif not report.one_tree:
            problems.append(
                "the reach verification did not test one known tree, so it proves "
                "no commit; prepare again on an unchanged checkout to run it again"
            )
        if recorded:
            outputs = verify.delivery_outputs(before_workspace, previous_runs, report)
            tree = _evidence_tree(checkout, before, outputs)
            _record_generated_intent(
                ws, kind="evidence", parent=before, target=result.target, tree=tree
            )
            commit.commit_paths(
                checkout,
                list(outputs),
                f"verify({ws.slug}): "
                + (
                    "reach verification of the merge candidate"
                    if not problems
                    else "unproved reach verification of the merge candidate"
                ),
                trailers=commit.feature_trailers(ws, list(outputs)),
            )
            _prove_generated_commit(ws, _rev(checkout, "HEAD"))
        if not asked.unattended and _check_failed(report) and _end_answer(ws):
            problems.append(
                "the merge check had a failed case or check, which the saved "
                "merge answer did not know, so that answer ended; after the "
                f"repair, if one is needed, `./adlc merge {ws.slug}` proposes "
                "the delivery again and the merge question comes again before "
                "the next merge check"
            )
    except StateError as error:
        if not _changed(checkout, records):
            raise
        # The run's record is written before the timeline is regenerated and
        # before the commit, so a refusal of either leaves the run on disk.
        raise StateError(
            f"{error}\nthe verification run is recorded in {records} and not committed",
            (f"{error.next_action}; then " if error.next_action else "")
            + _uncommitted_record_recovery(ws.slug),
        ) from None
    source = _rev(checkout, "HEAD")
    return _propose(
        ws,
        _delivery(
            ws,
            replace(
                result,
                source=source,
                verification=_summary(report),
                evidence=verify.render(report) if recorded else "",
                conflicts=(
                    () if problems else _conflicts(ws.root, result.target, source)
                ),
                problems=(
                    *problems,
                    *_checkout_problems(checkout, "the feature checkout"),
                ),
            ),
        ),
    )


def _failure(prepared: Prepared) -> str:
    return (
        prepared.acknowledged_failure
        if prepared.approval == "valid for this refresh"
        else prepared.open_failure
    ) or "none"


def _complete_locked_step(
    ws: Workspace,
    step: Executed,
    prepared: Prepared,
    *,
    invocation: str,
    summary: str,
    failure: str,
    used_candidate: bool,
    outer_done: list[str],
    include_tail: bool = True,
) -> Executed | None:
    """Finish unlocked post-push work after `heavy_run` releases; return `None` to refresh."""
    if step.needs_refresh:
        outer_done.extend(step.lines)
        return None
    if step.retryable or not step.post_completion_pending:
        return Executed(
            step.merge_commit,
            [*outer_done, *step.lines],
            retryable=step.retryable,
            attempts=step.attempts,
            retry_command=step.retry_command,
        )
    finished_lines = [*outer_done, *step.lines]
    if (
        step.pushed_commit
        and not prepared.unattended
        and _read_record(ws)[1]["full_run"]
    ):
        finished_lines.append(regression.start_full_run(ws.root, step.pushed_commit))
    if used_candidate:
        post = _execute_in_candidate(
            ws,
            replace(prepared, target=step.pushed_commit or prepared.target),
            invocation,
            summary,
            failure,
        )
        post_lines = [
            line for line in post.lines if line != "delivered: nothing remains"
        ]
        tail: list[str] = []
        if include_tail:
            if prepared.verification:
                tail.append(f"verification: {prepared.verification}")
            if prepared.open_failure and prepared.regression:
                tail.append(f"regression: {prepared.regression}")
        return Executed(
            post.merge_commit or step.merge_commit,
            [*finished_lines, *post_lines, *tail],
            attempts=step.attempts or post.attempts,
        )
    post_lines = _finish_after_push(ws, prepared, summary=summary, failure=failure)
    return Executed(
        verified_merge(ws),
        [*finished_lines, *post_lines],
        attempts=step.attempts,
    )


def prepare(
    ws: Workspace, *, continuation: str = "", operation: str = "prepare"
) -> Prepared:
    """Prepare one bounded delivery using candidate code and exact evidence."""
    rebuilt = _recover_generated_commit(ws)
    invocation = _invocation(ws, continuation, operation)
    if rebuilt:
        found = _resolve(ws)
        _count_candidate_round(ws, found.prepared, invocation)
        prepared = _prepare_in_candidate(
            Path(found.source_checkout), ws.slug, rebuilt, invocation
        )
    else:
        prepared = _prepare_round(ws, invocation)
    return _finalize_prepared(ws, prepared, invocation)


def _prepare_round(ws: Workspace, invocation: str) -> Prepared:
    found, checked, ready = _precheck_without_lock(ws)
    if not ready:
        return checked
    return _prepare_round_locked(ws, found, checked, invocation)


def deliver(ws: Workspace) -> Prepared | Executed:
    """Propose or deliver a closed feature under remote lease and local heavy-run locks.

    Attended proposals without a saved `go`, active delivery holds, already-merged
    features, and ineligible deliveries return immediately without acquiring the
    remote delivery lease or local `heavy_run`. Authorized target-pushing deliveries
    acquire `delivery_lease` on `origin` first (failing open when `origin` refuses
    `refs/adlc/delivery-lease/*`), then queue on local `heavy_run`, re-resolve and
    re-validate after acquisition, verify lease ownership before `push-main`, and
    release both locks before `post-completion`, `regression.start_full_run`, or an
    external refresh retry.
    """
    rebuilt = _recover_generated_commit(ws)
    invocation = _invocation(ws, "", "prepare")
    budget = heavy_run.AdmissionBudget()
    outer_done: list[str] = []
    used_candidate = bool(rebuilt)

    def _finish_already_merged(prepared: Prepared) -> Executed:
        summary, failure = prepared.completion_summary, _failure(prepared)
        if used_candidate:
            return _execute_in_candidate(ws, prepared, invocation, summary, failure)
        return _execute_inner(
            ws,
            source=prepared.source,
            target=prepared.target,
            open_failure=failure,
            summary=summary,
            invocation=invocation,
            prepared=prepared,
        )

    while True:
        _, prechecked, ready = _precheck_without_lock(ws)
        if not ready:
            prepared = _finalize_prepared(ws, prechecked, invocation)
            if prepared.eligible and (
                prepared.unattended or prepared.approval == "valid for this refresh"
            ):
                return _finish_already_merged(prepared)
            return prepared

        step: Executed | None = None
        prepared_locked: Prepared | None = None
        need_unlocked_already_merged = False
        try:
            with delivery_lease.held(
                ws.root, ws.slug, prechecked.target_ref, budget=budget
            ) as lease:
                with heavy_run.held("./adlc merge", ws.slug, budget=budget):
                    found, checked, ready_after = _precheck_without_lock(ws)
                    if not ready_after:
                        prepared_locked = _finalize_prepared(ws, checked, invocation)
                        if (
                            prepared_locked.already_merged
                            and prepared_locked.eligible
                            and (
                                prepared_locked.unattended
                                or prepared_locked.approval == "valid for this refresh"
                            )
                        ):
                            need_unlocked_already_merged = True
                        else:
                            return prepared_locked
                    elif checked.target_ref != prechecked.target_ref:
                        prepared_locked = _finalize_prepared(ws, checked, invocation)
                        step = Executed(
                            "",
                            [
                                f"delivery target changed to {checked.target_ref} while waiting; re-acquiring remote lease"
                            ],
                            needs_refresh=True,
                        )
                    else:
                        raw = _prepare_round_locked(
                            ws, found, checked, invocation, rebuilt_before=rebuilt
                        )
                        rebuilt = ""
                        prepared_locked = _finalize_prepared(ws, raw, invocation)
                        if prepared_locked.candidate:
                            used_candidate = True
                        if not (
                            prepared_locked.eligible
                            and (
                                prepared_locked.unattended
                                or prepared_locked.approval == "valid for this refresh"
                            )
                        ):
                            return prepared_locked
                        summary = prepared_locked.completion_summary
                        failure = _failure(prepared_locked)
                        if prepared_locked.candidate or used_candidate:
                            if not lease.verify_owned():
                                step = Executed(
                                    "",
                                    [
                                        f"remote delivery lease on {prepared_locked.target_ref} was lost before push; releasing locks to refresh"
                                    ],
                                    attempts=prepared_locked.attempts,
                                    needs_refresh=True,
                                )
                            else:
                                step = _execute_in_candidate(
                                    ws,
                                    prepared_locked,
                                    invocation,
                                    summary,
                                    failure,
                                    stop_after_push=True,
                                )
                        else:
                            step = _execute_inner(
                                ws,
                                source=prepared_locked.source,
                                target=prepared_locked.target,
                                summary=summary,
                                open_failure=failure,
                                invocation=invocation,
                                prepared=prepared_locked,
                                stop_after_push=True,
                                lease=lease,
                            )
        except heavy_run.AcquisitionExpired as error:
            return _finalize_prepared(
                ws, _expired_prepared(ws, prechecked, error), invocation
            )

        # Remote lease and local `heavy_run` are now released. Complete non-target writes or loop on refresh.
        assert prepared_locked is not None
        if need_unlocked_already_merged:
            return _finish_already_merged(prepared_locked)

        assert step is not None
        completed = _complete_locked_step(
            ws,
            step,
            prepared_locked,
            invocation=invocation,
            summary=prepared_locked.completion_summary,
            failure=_failure(prepared_locked),
            used_candidate=used_candidate,
            outer_done=outer_done,
        )
        if completed is None:
            continue
        return completed


def _finish_after_push(
    ws: Workspace, prepared: Prepared, *, summary: str, failure: str
) -> list[str]:
    """Run `post-completion` and build trailing verification lines outside `heavy_run`."""
    lines: list[str] = []
    current = _delivery(ws, _resolve(ws).prepared)
    observed_regression = (
        current.regression
        if current.open_failure
        else (prepared.regression if prepared.open_failure else "")
    )
    checked = [f"verification: {prepared.verification}"] if prepared.verification else []
    if observed_regression:
        checked.append(f"regression: {observed_regression}")
    if "post-completion" in current.remaining:
        _require_authority(ws, current, summary, failure, write="post-completion")
        try:
            lines += complete(ws, summary=summary)
        except StateError as error:
            seen = _delivery(ws, _resolve(ws).prepared)
            if seen.delivered and not seen.problems:
                lines.append("completion confirmed by read-back")
                return [*lines, *checked]
            raise StateError(
                "the delivery stopped at post-completion; "
                f"Git writes already landed\n{error}",
                error.next_action,
            ) from None
    elif not ws.state.get("task"):
        lines += complete(ws, summary=summary)
    else:
        from adlc import retrospective

        lines += [
            f"after the cutoff: {line}" for line in retrospective.pending_lines(ws)
        ]
    return [*lines, *checked]


def record_attempt(ws: Workspace) -> None:
    """Count an outer command of a closed feature's delivery."""
    close = execution.close_entry(ws.state)
    if close is None or ws.state.get("status") != "closed":
        return
    # Imported here: `coordination` imports the module that imports this one.
    from adlc import coordination

    path = ws.directory / coordination.STATE_FILE
    with coordination.coordination_lock(path):
        saved = coordination.DriverState.load(path, ws.slug, str(ws.root.resolve()))
        instant = state.now()
        coordination.record_observation(
            saved, "delivery-attempt", instant, tool=str(close.get("tool") or "")
        )
        saved.save(path)


def observe(ws: Workspace) -> Prepared:
    """Inspect delivery without making a merge candidate or a commit."""
    return approval_status(
        ws, _delivery(ws, _resolve(ws).prepared), ignore_invalid=True
    )


def _state_at_commit(root: Path, rev: str, rel_state: str) -> dict[str, Any]:
    """Read a workspace state YAML blob at `rev`, or `{}` when absent."""
    result = _git(root, "show", f"{rev}:{rel_state}")
    if result.returncode:
        return {}
    try:
        parsed = yaml.safe_load(result.stdout)
    except yaml.YAMLError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _introducing_stage_commit(
    ws: Workspace,
    stage_commits: set[str],
    raw_changed: dict[str, set[str]],
    predicate: Callable[[dict[str, Any]], bool],
) -> str:
    """The single `./adlc commit` commit in `stage_commits` whose state satisfies
    `predicate` while its first parent's state does not, or `""`."""
    rel_state = ws.path.relative_to(ws.root).as_posix()
    matches: list[str] = []
    for oid in stage_commits:
        if rel_state not in raw_changed.get(oid, set()):
            continue
        current = _state_at_commit(ws.root, oid, rel_state)
        if not predicate(current):
            continue
        parent = _state_at_commit(ws.root, f"{oid}^", rel_state)
        if not predicate(parent):
            matches.append(oid)
    return matches[0] if len(matches) == 1 else ""


def _proved_generated_commits(ws: Workspace, commits: set[str]) -> set[str]:
    """Commits in `commits` that match `./adlc merge`'s own proved `target`
    or `evidence` commits in `refs/adlc/delivery/<slug>`."""
    if not commits:
        return set()
    try:
        _, record = _read_record(ws)
    except StateError:
        return set()
    proved: set[str] = set()
    for proof in record.get("proofs") or []:
        if not isinstance(proof, dict):
            continue
        oid = str(proof.get("commit") or "")
        if oid not in commits:
            continue
        try:
            tree, parents = _commit_shape(ws.root, oid)
        except StateError:
            continue
        expected = [proof.get("parent")] + (
            [proof.get("target")] if proof.get("kind") == "target" else []
        )
        if tree != proof.get("tree") or parents != expected:
            continue
        if proof.get("kind") == "target":
            try:
                if tree != _merge_tree(
                    ws.root, str(proof["parent"]), str(proof["target"])
                ):
                    continue
            except StateError:
                continue
        proved.add(oid)
    return proved


def _workspace_prefix(ws: Workspace) -> str:
    return workspace.relative_workspace_dir(ws.root, ws.slug).as_posix() + "/"


def _is_non_inert_outside_workspace(ws: Workspace, path: str, ws_prefix: str) -> bool:
    return not path.startswith(ws_prefix) and not affected.is_inert(path, root=ws.root)


def _merged_default_bases(root: Path, refs: list[str], source: str) -> list[str]:
    """Distinct default-branch merge bases already integrated into `source`."""
    bases: list[str] = []
    for ref in refs:
        mb = _git(root, "merge-base", source, ref).stdout.strip()
        if mb and mb not in bases:
            bases.append(mb)
    return bases


def _non_inert_tree_matches(
    ws: Workspace,
    reviewed_commit: str,
    merged_bases: list[str],
    source: str,
    ws_prefix: str,
) -> bool:
    """Whether `source` has zero non-inert differences outside `ws_prefix`
    from `reviewed_commit` cleanly merged with an integrated default-branch base."""
    if not reviewed_commit or not source:
        return False
    for mb in merged_bases or [reviewed_commit]:
        try:
            ancestor = _is_ancestor(ws.root, mb, reviewed_commit)
        except StateError:
            continue
        if ancestor:
            expected_tree = _rev(ws.root, f"{reviewed_commit}^{{tree}}")
        else:
            merged = _git(ws.root, "merge-tree", "--write-tree", reviewed_commit, mb)
            if merged.returncode != 0 or not merged.stdout.strip():
                continue
            expected_tree = merged.stdout.splitlines()[0].strip()
        if not expected_tree:
            continue
        diff = _git(
            ws.root,
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "-r",
            "-z",
            expected_tree,
            source,
        )
        if diff.returncode != 0:
            continue
        changed_paths = [path for path in diff.stdout.split("\0") if path]
        if not any(
            _is_non_inert_outside_workspace(ws, path, ws_prefix)
            for path in changed_paths
        ):
            return True
    return False


def _post_close_repair_commits(
    ws: Workspace, close: dict[str, Any], source: str
) -> tuple[dict[str, set[str]], set[str], dict[str, set[str]], list[str]]:
    """Non-inert post-close commits outside `docs/features/<slug>/`, plus the
    `./adlc commit` set, raw changed-path map, and integrated default bases."""
    from adlc import coordination

    close_base = str(close.get("base_commit") or "")
    if not close_base or not _rev(ws.root, f"{close_base}^{{commit}}"):
        raise StateError(
            "the close entry's base_commit is unreadable; post-close review coverage cannot be checked",
            "fetch or repair the feature history before delivery",
        )
    refs = coordination._target_branch_exclusions(
        ws.root, close_base, source, feature=ws.state
    )
    merged_bases = _merged_default_bases(ws.root, refs, source)
    changed = coordination._changed_by_commit(ws.root, close_base, source, refs=refs)
    raw_changed = {oid: set(paths) for oid, paths in changed.items()}
    stage_commits = coordination._stage_commits(ws.root, ws.slug, raw_changed)
    close_seq = close.get("seq")
    close_commit = (
        _introducing_stage_commit(
            ws,
            stage_commits,
            raw_changed,
            lambda rec: any(
                isinstance(e, dict)
                and e.get("stage") == "close"
                and e.get("seq") == close_seq
                for e in rec.get("history") or []
            ),
        )
        if type(close_seq) is int
        else ""
    )
    coordination._drop_target_branch_conflicts(ws.root, changed, ws.slug, refs=refs)
    proved = _proved_generated_commits(ws, set(changed))
    ws_prefix = _workspace_prefix(ws)
    repair_commits: dict[str, set[str]] = {}
    for oid, paths in changed.items():
        if oid in proved:
            continue
        if close_commit and _is_ancestor(ws.root, oid, close_commit):
            continue
        non_inert = {
            path
            for path in paths
            if _is_non_inert_outside_workspace(ws, path, ws_prefix)
        }
        if non_inert:
            repair_commits[oid] = non_inert
    if (
        repair_commits
        and not workflow_rules.open_reviews(ws.state)
        and not workflow_rules._revised_object(ws.state, stops.for_record(ws.state))
        and _non_inert_tree_matches(
            ws, close_commit or close_base, merged_bases, source, ws_prefix
        )
    ):
        repair_commits = {}
    return repair_commits, stage_commits, raw_changed, merged_bases


def _critic_covers_post_close(
    ws: Workspace,
    entry: dict[str, Any],
    repair_commits: dict[str, set[str]],
    stage_commits: set[str],
    raw_changed: dict[str, set[str]],
    table: policy.Policy,
    extra_producers: tuple[tuple[str, str], ...],
    *,
    source: str,
    merged_bases: list[str],
) -> bool:
    """Whether `entry` is a closed post-close critic whose
    coverage commit covers every non-inert post-close repair commit (or whose
    clean merge with an integrated default-branch base matches `source`'s whole
    non-inert tree)."""
    if workflow_rules.is_open(entry):
        return False
    if ws.state.get("execution_mode") != "lead":
        stage = str(entry.get("stage") or "")
        tool = str(entry.get("tool") or "")
        model = str(entry.get("model") or "")
        effort = str(entry.get("effort") or "")
        provider = str(entry.get("provider") or "")
        phases = tuple(str(p) for p in entry.get("phases") or [])
        verdict = stage_selection.verdict_of(
            table,
            ws.state,
            stage,
            tool=tool,
            model=model,
            effort=effort,
            provider=provider,
            phases=phases,
            extra_producers=extra_producers,
        )
        if verdict.same_provider_as_producer or verdict.producer_unproved:
            return False
        critic_provider = verdict.provider
        if critic_provider == policy.UNKNOWN:
            critic_provider = stage_selection.tool_provider(table, tool, model)
        if critic_provider == policy.UNKNOWN or critic_provider in verdict.producers:
            return False

    coverage_commit = str(entry.get("reviewed_sha") or entry.get("base_commit") or "")
    if workflow_rules.unresolved_findings(entry):
        decisive = [
            p
            for p in entry.get("resolution") or []
            if isinstance(p, dict) and p.get("outcome") != "record"
        ]
        if not decisive or decisive[-1].get("outcome") != "all-closed":
            return False
        pass_seq = decisive[-1].get("seq")
        entry_seq = entry.get("seq")
        if type(pass_seq) is int and type(entry_seq) is int:
            resolved_commit = _introducing_stage_commit(
                ws,
                stage_commits,
                raw_changed,
                lambda rec: any(
                    isinstance(e, dict)
                    and e.get("seq") == entry_seq
                    and any(
                        isinstance(r, dict)
                        and r.get("seq") == pass_seq
                        and r.get("outcome") == "all-closed"
                        for r in e.get("resolution") or []
                    )
                    for e in rec.get("history") or []
                ),
            )
            if resolved_commit:
                coverage_commit = resolved_commit
    if not coverage_commit or not _rev(ws.root, f"{coverage_commit}^{{commit}}"):
        return False
    if all(
        _is_ancestor(ws.root, repair_oid, coverage_commit)
        for repair_oid in repair_commits
    ):
        return True
    return _non_inert_tree_matches(
        ws, coverage_commit, merged_bases, source, _workspace_prefix(ws)
    )


def uncovered_reviews(ws: Workspace, *, source: str = "", merged_bases: list[str] | None = None) -> list[str]:
    """Apply the same target-advance proof before close and at delivery."""
    from adlc import coordination

    tree = affected.tree_hash(ws.root, ws.slug, revision=source) if source else affected.tree_hash(ws.root, ws.slug)

    def target_advance(entry: dict[str, Any]) -> bool:
        reviewed = entry.get("reviewed_sha")
        head = source or state.head(ws.root)
        if not reviewed or not head or reviewed == head:
            return False
        if not source and tree != affected.tree_hash(ws.root, ws.slug, revision=head):
            return False
        # A clean target merge proves nothing about a dirty reviewed checkout.
        if affected.tree_hash(ws.root, ws.slug, revision=reviewed) not in (
            entry["reviewed_tree"], entry.get("reviewed_tracked_tree")
        ):
            return False
        bases = merged_bases
        if bases is None:
            try:
                refs = coordination._target_branch_exclusions(ws.root, reviewed, head, feature=ws.state)
            except coordination.Stop:
                return False
            bases = _merged_default_bases(ws.root, refs, head)
        return bool(bases) and _non_inert_tree_matches(ws, reviewed, bases, head, _workspace_prefix(ws))

    return workflow_rules.uncovered_reviews(ws.state, tree, target_advance=target_advance)


def _missing_post_close_critics(
    ws: Workspace, *, source: str
) -> tuple[dict[str, set[str]], list[str]]:
    """Return `(repair_commits, missing_critics)` for a closed feature at `source`."""
    from adlc import coordination

    close = execution.close_entry(ws.state)
    if close is None or ws.state.get("status") != "closed":
        return {}, []
    repair_commits, stage_commits, raw_changed, merged_bases = (
        _post_close_repair_commits(ws, close, source)
    )
    if any("reviewed_tree" in e and e.get("stage") in ("code-review", "code-security-review")
           for e in ws.state.get("history", [])):
        uncovered = uncovered_reviews(ws, source=source, merged_bases=merged_bases)
        if uncovered:
            return repair_commits, uncovered
    if not repair_commits:
        return {}, []
    close_seq = close.get("seq") if type(close.get("seq")) is int else 0
    required = ["code-review"]
    if (
        ws.state.get("risk") == "high"
        and "code-security-review" not in workflow_rules.accepted_skips(ws.state)
    ):
        required.append("code-security-review")
    table = policy.load(ws.root)
    extra_producers = coordination.delivery_repair_producers(ws, table)
    post_close_entries = [
        e
        for e in ws.state.get("history") or []
        if isinstance(e, dict)
        and type(e.get("seq")) is int
        and e["seq"] > close_seq
    ]
    missing: list[str] = []
    for critic in required:
        covered = any(
            e.get("stage") == critic
            and _critic_covers_post_close(
                ws,
                e,
                repair_commits,
                stage_commits,
                raw_changed,
                table,
                extra_producers,
                source=source,
                merged_bases=merged_bases,
            )
            for e in post_close_entries
        )
        if not covered:
            missing.append(critic)
    return repair_commits, missing


def post_close_review_next(ws: Workspace) -> workflow_rules.NextStage:
    """The post-close review or resolve stage owed by unreviewed post-close code
    repairs on a closed feature, or an empty `NextStage` when none is owed."""
    from adlc import coordination

    close = execution.close_entry(ws.state)
    if close is None or ws.state.get("status") != "closed":
        return workflow_rules.NextStage(stage="", text="none")
    derived = workflow_rules.derive_next_stage(ws.state)
    if derived.stage:
        return derived
    try:
        source_ref = workspace.feature_branch(ws.root, ws.slug, ws.state)
    except ValueError:
        return workflow_rules.NextStage(stage="", text="none (closed)")
    source = _rev(ws.root, f"refs/heads/{source_ref}")
    if not source:
        return workflow_rules.NextStage(stage="", text="none (closed)")
    try:
        repair_commits, missing = _missing_post_close_critics(ws, source=source)
    except (StateError, ValueError, coordination.Stop):
        return workflow_rules.NextStage(stage="", text="none (closed)")
    if not missing:
        return workflow_rules.NextStage(stage="", text="none (closed)")
    phases = workflow_rules.coverage(ws.state).implemented or ("ph1-post-close-repair",)
    critic = missing[0]
    return workflow_rules.NextStage(
        stage=critic,
        text=f"{critic} (phases {', '.join(phases)})",
        phases=phases,
    )


def _post_close_review_problems(ws: Workspace, *, source: str) -> list[str]:
    """Delivery problems when non-inert post-close code repairs lack independent
    post-close review coverage or still have open findings or a `revised` pass."""
    from adlc import coordination

    close = execution.close_entry(ws.state)
    if close is None or ws.state.get("status") != "closed":
        return []
    try:
        repair_commits, missing = _missing_post_close_critics(ws, source=source)
    except (StateError, coordination.Stop) as error:
        return [
            f"post-close review coverage could not be verified: {error}; "
            f"repair the branch or record and run `./adlc orca plan {ws.slug}`"
        ]
    if not repair_commits and not missing:
        return []
    problems: list[str] = []
    opened = workflow_rules.open_reviews(ws.state)
    if opened:
        names = ", ".join(str(e.get("stage")) for e in opened)
        problems.append(
            f"post-close code repairs have open findings in {names}: "
            f"complete `resolve` (`./adlc orca plan {ws.slug}` or "
            f"`./adlc begin resolve {ws.slug}`) before delivery"
        )
    revised = workflow_rules._revised_object(ws.state, stops.for_record(ws.state))
    if revised:
        problems.append(
            f"post-close code repairs await `{revised}` after a revised resolve pass: "
            f"complete `{revised}` (`./adlc orca plan {ws.slug}` or "
            f"`./adlc begin {revised} {ws.slug}`) before delivery"
        )
    if not opened and not revised:
        for critic in missing:
            if ws.state.get("execution_mode") == "lead":
                problems.append(
                    f"[review-covers-delivery] {critic} does not cover the product tree. "
                    f"Run ./adlc critic launch {ws.slug} before delivery."
                )
                continue
            problems.append(
                f"post-close non-inert code repairs lack a completed independent "
                f"`{critic}`: run `./adlc orca plan {ws.slug}` or "
                f"`./adlc begin {critic} {ws.slug}` before delivery"
            )
    return problems


def _resolve(ws: Workspace) -> _Found:
    """Fetch both branches, resolve the commits and the feature checkout, and
    check them; write nothing but the two remote-tracking refs.

    The target is origin's selected target branch as fetched here, never the local
    branch: the push writes origin, and the local branch is the operator's,
    which can hold commits origin lacks or lag behind it. An unreadable
    origin, or one without the selected target branch, leaves the target unknown,
    and that problem stops the delivery.
    """
    root = ws.root
    close = execution.close_entry(ws.state)
    if close is None or ws.state.get("status") != "closed":
        raise StateError(
            f"{ws.slug} has no terminal close entry: a merge follows `close`",
            f"run the close stage first: `./adlc begin close {ws.slug} --tool <tool>`",
        )
    try:
        source_ref = workspace.feature_branch(root, ws.slug, ws.state)
    except ValueError as error:
        raise StateError(str(error), "then run the same command again") from None
    source = _rev(root, f"refs/heads/{source_ref}")
    if not source:
        raise StateError(
            f"branch {source_ref} does not exist",
            "check out or fetch the feature branch",
        )
    try:
        target_ref = workspace.selected_branch_name(root, ws.state)
    except ValueError as error:
        raise StateError(
            str(error), "fetch the selected branch before delivery"
        ) from None
    remote, unread = _fetch(root, (target_ref, source_ref))
    target = remote.get(target_ref, "")
    problems: list[str] = []
    if unread:
        problems.append(unread)
    elif not target:
        problems.append(f"origin has no {target_ref} branch to deliver the merge to")
    source_checkout = _worktrees(root).get(f"refs/heads/{source_ref}", "")
    if source_checkout:
        problems += _checkout_problems(Path(source_checkout), "the feature checkout")
    already = bool(target) and _is_ancestor(root, source, target)
    if not already:
        hold = delivery_hold.read(root, ws.slug)
        if hold is not None:
            problems.append(delivery_hold.format_problem(ws.slug, hold))
        problems += _post_close_review_problems(ws, source=source)
    prepared = Prepared(
        source_ref=source_ref,
        source=source,
        destination=_destination(root),
        target_ref=target_ref,
        target=target,
        conflicts=(_conflicts(root, target, source) if target and not already else ()),
        problems=tuple(problems),
        already_merged=already,
        remote_source=remote.get(source_ref, ""),
        # A missing local branch fails the count, which reads as none.
        unpushed=_count(root, f"{target}..refs/heads/{target_ref}") if target else 0,
    )
    return _Found(prepared=prepared, source_checkout=source_checkout)


def _delivery(ws: Workspace, prepared: Prepared) -> Prepared:
    """`prepared` with the delivery writes that remain."""
    root = ws.root
    source, remote_source = prepared.source, prepared.remote_source
    already = prepared.already_merged
    # Each write remains until Git or the issue shows it done, so a write that
    # failed or was never run is offered again and a done one never repeats;
    # an ancestry Git cannot answer keeps the write, and a non-forced push
    # then settles it.
    remaining: list[str] = []
    if not remote_source or not workspace.is_ancestor(root, source, remote_source):
        remaining.append("publish-branch")
    if not already:
        # No ref holds the merge commit until the push, so after a refused
        # push the next execute creates it again.
        remaining += ["merge", "push-main"]
    completion = ""
    if ws.state.get("task"):
        # The completion cannot exist before the merge, so no read is made.
        completion, confirmed = (
            ("posted by the delivery after the merge", False)
            if not already
            else _completion(ws)
        )
        if not confirmed:
            remaining.append("post-completion")
    prepared = replace(
        prepared,
        remaining=tuple(remaining),
        completion=completion,
        unattended=stops.MERGE
        not in stops.effective(
            ws.state,
            root=ws.root,
            destination=prepared.target_ref,
            source=prepared.source_ref if "publish-branch" in remaining else "",
        ).approvals,
    )
    # A completed delivery asks nothing. Every remaining write still checks
    # current material conditions, including the failing tested commit.
    if not prepared.remaining or not prepared.target:
        return prepared
    return _regression(ws, prepared)


def _regression(ws: Workspace, prepared: Prepared) -> Prepared:
    """`prepared` with origin's batch regression state at its target.

    An attended merge question shows an open failure, so the operator's `go`
    decides whether the feature joins the selected target branch before the
    repair. An unread state is never "no failure" and stops every delivery,
    while an unattended delivery records an open batch failure without blocking
    the merge. The reminder of a due batch run is filled for an unattended
    delivery too, where nobody reads it and it starts nothing.
    """
    try:
        found = regression.delivery_history(
            ws.root, prepared.target_ref, prepared.target
        )
    except StateError as error:
        return replace(
            prepared,
            regression="unreadable",
            problems=(
                *prepared.problems,
                f'{error}; an unread regression state is never "no failure", '
                f"so the delivery waits: {error.next_action}",
            ),
        )
    failure = found.open_failure
    if failure:
        line = f"open failure at {regression.failure_line(failure)}"
    elif found.last_passed:
        line = f"no open failure; last passed {found.last_passed.commit}"
    else:
        line = "no batch result yet"
    return replace(
        prepared,
        regression=line,
        open_failure=failure.commit if failure else "",
        reminder=regression.reminder(found, regression.load(ws.root), clock.utc_now()),
    )


def _completion(ws: Workspace) -> tuple[str, bool]:
    """What the issue shows of the completion, and whether it is confirmed; an
    issue that cannot be read is unconfirmed, never a pass."""
    try:
        seen = linear.completion_posted(linear.client(), ws)
    except (StateError, orca_cli.OrcaError) as error:
        return f"the completion is unconfirmed: {error}", False
    if not seen.commented:
        return f"{seen.issue} has no completion comment ({seen.state})", False
    if not seen.finished:
        return (
            f"{seen.issue} has the completion comment and is {seen.state}; the "
            "state move remains",
            False,
        )
    return f"{seen.issue} has the completion comment and is {seen.state}", True


def _unattended_summary(ws: Workspace) -> str:
    """Describe the closed result."""
    from adlc import retrospective

    close = execution.close_entry(ws.state) or {}
    return "\n".join(
        [
            str(close.get("notes") or f"Completed {ws.slug}."),
            *retrospective.written_sections(ws),
            retrospective.summary_line(ws.state),
        ]
    )


def _prepared_from_evidence(ws: Workspace, found: Prepared) -> Prepared | None:
    """Recover a candidate child's just-committed proof without preparing twice."""
    invocation = _read_record(ws)[1]["invocation"] or {}
    if not invocation.get("count") or invocation.get("pair") != [
        found.source,
        found.target,
    ]:
        return None
    runs = verify.delivery_inputs(ws)
    if not runs:
        return None
    latest = runs[-1]
    proof = latest.get("delivery_proof") or {}
    tree = affected.tree_hash(ws.root, ws.slug)
    if (
        proof.get("version") == 1
        and proof.get("target") == found.target
        and proof.get("tree") == tree
        and latest.get("scope") == "final"
        and latest.get("passed") is True
        and latest.get("final_result") == "passed"
        and latest.get("tree_before") == latest.get("tree_after") == tree
        and tree != "unknown"
        and verify.has_delivery_policy(
            latest, ws.root, slug=ws.slug, target=found.target
        )
    ):
        return approval_status(
            ws,
            replace(
                found,
                verification="; ".join(
                    [
                        "short checks passed; full regression pending",
                        *kpi.deferred_lines(latest.get("suites")),
                        *kpi.deferred_browser_lines(latest.get("checks")),
                    ]
                ),
            ),
        )
    return None


def execute(
    ws: Workspace,
    *,
    source: str,
    target: str,
    open_failure: str,
    summary: str,
    continuation: str = "",
    prepared: Prepared | None = None,
    candidate: bool = False,
    stop_after_push: bool = False,
) -> Executed:
    """Deliver the approved feature, refreshing only proved candidates."""
    linear.refuse_secret_shaped(summary, "--summary")
    rebuilt = _recover_generated_commit(ws)
    operation = (
        (_read_record(ws)[1]["invocation"] or {}).get("operation", "execute")
        if continuation and (prepared is not None or candidate)
        else "execute"
    )
    invocation = _invocation(ws, continuation, operation)
    if (
        not stop_after_push
        and not candidate
        and not os.environ.get(heavy_run.HOLDER_VARIABLE)
    ):
        return _execute_with_outer_lock(
            ws,
            source=source,
            target=target,
            open_failure=open_failure,
            summary=summary,
            invocation=invocation,
            prepared=prepared,
            rebuilt=rebuilt,
        )
    return _execute_inner(
        ws,
        source=source,
        target=target,
        open_failure=open_failure,
        summary=summary,
        invocation=invocation,
        prepared=prepared,
        rebuilt=rebuilt,
        stop_after_push=stop_after_push,
    )


def _execute_inner(
    ws: Workspace,
    *,
    source: str,
    target: str,
    open_failure: str,
    summary: str,
    invocation: str,
    prepared: Prepared | None = None,
    rebuilt: str = "",
    stop_after_push: bool = False,
    lease: delivery_lease.LeaseHandle | None = None,
) -> Executed:
    """Execute delivery writes for an already-opened invocation."""
    if rebuilt:
        found = _resolve(ws)
        _count_candidate_round(ws, found.prepared, invocation)
        return _execute_in_candidate(
            ws,
            found.prepared,
            invocation,
            summary,
            open_failure,
            stop_after_push=stop_after_push,
        )
    done: list[str] = []
    while True:
        found = _delivery(ws, _resolve(ws).prepared)
        if found.delivered and not found.problems:
            if not ws.state.get("task"):
                done += complete(ws, summary=summary)
            return Executed(verified_merge(ws), [*done, "delivered: nothing remains"])
        _require_authority(ws, found, summary, open_failure)
        if prepared is not None:
            runs = verify.delivery_inputs(ws)
            if not runs or not verify.has_delivery_policy(
                runs[-1], ws.root, slug=ws.slug, target=found.target
            ):
                prepared = None
        if prepared is None and not found.already_merged:
            prepared = _prepared_from_evidence(ws, found)
        if prepared is not None and (prepared.source, prepared.target) == (
            found.source,
            found.target,
        ):
            fresh, prepared = prepared, None
        else:
            prepared = None
            fresh = found if found.already_merged else _prepare_round(ws, invocation)
        if fresh.retryable:
            return Executed(
                "", [*done, *fresh.lines()], True, fresh.attempts, fresh.retry_command
            )
        if fresh.candidate:
            # The prepare handed control to candidate code. This process may
            # hand execution on, but performs no delivery write afterwards.
            if lease is not None and not lease.verify_owned():
                return Executed(
                    "",
                    [
                        *done,
                        f"remote delivery lease on {fresh.target_ref} was lost before push; releasing locks to refresh",
                    ],
                    attempts=fresh.attempts,
                    needs_refresh=True,
                )
            return _execute_in_candidate(
                ws,
                fresh,
                invocation,
                summary,
                open_failure,
                stop_after_push=stop_after_push,
            )
        _require_authority(ws, fresh, summary, open_failure)
        # The report after the delivery names each suite the passed check
        # deferred and its reason, so no reader takes the merge for a full pass.
        checked = [f"verification: {fresh.verification}"] if fresh.verification else []
        observed_regression = fresh.regression if fresh.open_failure else ""
        head = fresh.target
        pushed_commit = ""
        refresh = False
        writes = (
            tuple(w for w in fresh.remaining if w != "post-completion")
            if stop_after_push
            else fresh.remaining
        )
        for write in writes:
            current = _delivery(ws, _resolve(ws).prepared)
            _require_authority(ws, current, summary, open_failure, write=write)
            if current.open_failure:
                observed_regression = current.regression
            expected_target = (
                head
                if write == "post-completion" and "push-main" in fresh.remaining
                else fresh.target
            )
            if current.source != fresh.source or current.target != expected_target:
                refresh = True
                break
            # Only the exact source whose complete final evidence just passed
            # can reach a write. Origin movement never substitutes a tree.
            try:
                if write == "publish-branch":
                    done.append(
                        _push(
                            ws.root,
                            fresh.source,
                            fresh.source_ref,
                            "repair the non-forced feature publication, then retry with the saved approval",
                        )
                    )
                elif write == "merge":
                    head = _merge(ws.root, fresh)
                    _save_record(
                        ws,
                        "publication",
                        publication={
                            "destination": fresh.destination,
                            "target_ref": fresh.target_ref,
                            "source_ref": fresh.source_ref,
                            "source": fresh.source,
                            "target": fresh.target,
                            "commit": head,
                            "confirmed": False,
                        },
                    )
                    done.append(
                        f"merged {fresh.source_ref} into {fresh.target_ref}: {head}"
                    )
                elif write == "push-main":
                    if lease is not None and not lease.verify_owned():
                        done.append(
                            f"remote delivery lease on {fresh.target_ref} was lost before push; releasing locks to refresh"
                        )
                        refresh = True
                        break
                    done.append(
                        _push(
                            ws.root,
                            head,
                            fresh.target_ref,
                            "retry delivery with the saved approval after repairing the write",
                        )
                    )
                    pushed_commit = head
                    publication = _read_record(ws)[1].get("publication")
                    if publication:
                        _save_record(
                            ws,
                            "publication",
                            publication={**publication, "confirmed": True},
                        )
                    done.append(_fast_forward_local(ws.root, fresh.target_ref, head))
                    # A `no-stops` delivery asks nobody, so it starts no run:
                    # its record can still hold an earlier attended `go`.
                    if (
                        not stop_after_push
                        and not fresh.unattended
                        and _read_record(ws)[1]["full_run"]
                    ):
                        done.append(regression.start_full_run(ws.root, head))
                else:
                    done += complete(ws, summary=summary)
            except StateError as error:
                # Read back an uncertain response before considering another
                # write. Only a proved advancing target is a refresh signal.
                seen = _delivery(ws, _resolve(ws).prepared)
                if write == "post-completion" and seen.delivered and not seen.problems:
                    if seen.open_failure:
                        observed_regression = seen.regression
                    tail = (
                        [*checked, f"regression: {observed_regression}"]
                        if observed_regression
                        else checked
                    )
                    return Executed(
                        verified_merge(ws),
                        [*done, "completion confirmed by read-back", *tail],
                    )
                if (
                    write == "push-main"
                    and isinstance(error, _NonFastForward)
                    and not seen.problems
                    and seen.target != fresh.target
                    and _is_ancestor(ws.root, fresh.target, seen.target)
                ):
                    refresh = True
                    break
                raise StateError(
                    f"the delivery stopped at {write}; standing before it: "
                    + ("; ".join(done) or "nothing")
                    + f"\n{error}",
                    error.next_action,
                ) from None
        if refresh:
            if stop_after_push:
                return Executed(
                    "", done, attempts=fresh.attempts, needs_refresh=True
                )
            continue
        if stop_after_push:
            return Executed(
                head,
                done,
                attempts=fresh.attempts,
                pushed_commit=pushed_commit,
                post_completion_pending=True,
            )
        if not ws.state.get("task"):
            done += complete(ws, summary=summary)
        elif "post-completion" not in fresh.remaining:
            from adlc import retrospective

            done += [
                f"after the cutoff: {line}" for line in retrospective.pending_lines(ws)
            ]
        if observed_regression:
            checked.append(f"regression: {observed_regression}")
        return Executed(verified_merge(ws), [*done, *checked], attempts=fresh.attempts)


def _execute_with_outer_lock(
    ws: Workspace,
    *,
    source: str,
    target: str,
    open_failure: str,
    summary: str,
    invocation: str,
    prepared: Prepared | None,
    rebuilt: str,
) -> Executed:
    """Acquire `heavy_run` around target-pushing standalone `--execute` attempts."""
    budget = heavy_run.AdmissionBudget()
    outer_done: list[str] = []
    used_candidate = bool(rebuilt)
    current_prepared = prepared
    while True:
        pre = _delivery(ws, _resolve(ws).prepared)
        if pre.delivered and not pre.problems:
            if not ws.state.get("task"):
                outer_done += complete(ws, summary=summary)
            return Executed(
                verified_merge(ws), [*outer_done, "delivered: nothing remains"]
            )
        _require_authority(ws, pre, summary, open_failure)
        if pre.already_merged:
            if used_candidate:
                return _execute_in_candidate(ws, pre, invocation, summary, open_failure)
            step = _execute_inner(
                ws,
                source=pre.source,
                target=pre.target,
                open_failure=open_failure,
                summary=summary,
                invocation=invocation,
                prepared=current_prepared,
            )
            return Executed(
                step.merge_commit,
                [*outer_done, *step.lines],
                retryable=step.retryable,
                attempts=step.attempts,
                retry_command=step.retry_command,
            )
        step_locked: Executed | None = None
        locked_prepared: Prepared | None = None
        need_unlocked_already_merged = False
        try:
            with delivery_lease.held(
                ws.root, ws.slug, pre.target_ref, budget=budget
            ) as lease:
                with heavy_run.held("./adlc merge", ws.slug, budget=budget):
                    found = _delivery(ws, _resolve(ws).prepared)
                    if found.delivered and not found.problems:
                        need_unlocked_already_merged = True
                        locked_prepared = found
                    else:
                        _require_authority(ws, found, summary, open_failure)
                        if found.already_merged:
                            need_unlocked_already_merged = True
                            locked_prepared = found
                        elif found.target_ref != pre.target_ref:
                            locked_prepared = found
                            step_locked = Executed(
                                "",
                                [
                                    f"delivery target changed to {found.target_ref} while waiting; re-acquiring remote lease"
                                ],
                                needs_refresh=True,
                            )
                        else:
                            if rebuilt:
                                _count_candidate_round(ws, found, invocation)
                                used_candidate = True
                                if not lease.verify_owned():
                                    step_locked = Executed(
                                        "",
                                        [
                                            f"remote delivery lease on {found.target_ref} was lost before push; releasing locks to refresh"
                                        ],
                                        attempts=found.attempts,
                                        needs_refresh=True,
                                    )
                                else:
                                    step_locked = _execute_in_candidate(
                                        ws,
                                        found,
                                        invocation,
                                        summary,
                                        open_failure,
                                        stop_after_push=True,
                                    )
                                rebuilt = ""
                                locked_prepared = found
                            else:
                                before_source = found.source
                                preserved_verification = (
                                    current_prepared.verification
                                    if current_prepared is not None
                                    else ""
                                )
                                step_locked = _execute_inner(
                                    ws,
                                    source=source,
                                    target=target,
                                    open_failure=open_failure,
                                    summary=summary,
                                    invocation=invocation,
                                    prepared=current_prepared,
                                    stop_after_push=True,
                                    lease=lease,
                                )
                                current_prepared = None
                                source_now = _rev(ws.root, f"refs/heads/{found.source_ref}")
                                if source_now != before_source:
                                    used_candidate = True
                                # Only the candidate can read a stops file whose
                                # format changed in the merge. It reads the
                                # delivery again in _complete_locked_step.
                                after_push = (
                                    replace(found, source=source_now)
                                    if used_candidate
                                    else _delivery(ws, _resolve(ws).prepared)
                                )
                                locked_prepared = replace(
                                    after_push,
                                    verification=preserved_verification
                                    or after_push.verification,
                                    regression=found.regression or after_push.regression,
                                    open_failure=found.open_failure
                                    or after_push.open_failure,
                                )
        except heavy_run.AcquisitionExpired as error:
            raise StateError(
                str(error),
                f"inspect the holder and run `./adlc merge {ws.slug}` again; the saved approval remains",
            ) from None

        if need_unlocked_already_merged:
            if used_candidate and locked_prepared is not None:
                return _execute_in_candidate(
                    ws, locked_prepared, invocation, summary, open_failure
                )
            step = _execute_inner(
                ws,
                source=source,
                target=target,
                open_failure=open_failure,
                summary=summary,
                invocation=invocation,
            )
            return Executed(
                step.merge_commit,
                [*outer_done, *step.lines],
                retryable=step.retryable,
                attempts=step.attempts,
                retry_command=step.retry_command,
            )

        assert step_locked is not None and locked_prepared is not None
        completed = _complete_locked_step(
            ws,
            step_locked,
            locked_prepared,
            invocation=invocation,
            summary=summary,
            failure=open_failure,
            used_candidate=used_candidate,
            outer_done=outer_done,
            include_tail=False,
        )
        if completed is None:
            continue
        return completed


def _require_authority(
    ws: Workspace, prepared: Prepared, summary: str, failure: str, *, write: str = ""
) -> None:
    if prepared.problems or prepared.conflicts:
        raise StateError(
            "the delivery cannot run: "
            + "; ".join([*prepared.problems, *prepared.conflicts]),
            f"repair the technical condition, then run `./adlc merge {ws.slug}`",
        )
    workflow = stops.effective(
        ws.state,
        root=ws.root,
        destination=prepared.target_ref,
        source=prepared.source_ref if write == "publish-branch" or (not write and "publish-branch" in prepared.remaining) else "",
    )
    if stops.MERGE not in workflow.approvals:
        return
    status = approval_status(ws, prepared)
    if status.approval != "valid for this refresh":
        raise StateError(
            f"delivery approval is {status.approval}: {status.approval_reason}",
            f"run `./adlc merge {ws.slug}` and record the required concrete answer",
        )
    _, record = _read_record(ws)
    if (
        summary.strip() != record["summary"]
        or ("" if failure == "none" else failure) != record["proposal"]["failure"]
    ):
        raise StateError(
            "the summary or exception differs from the saved answer",
            "use the recorded delivery answer; a changed decision needs a new concrete approval",
        )


def _execute_in_candidate(
    ws: Workspace,
    prepared: Prepared,
    invocation: str,
    summary: str,
    failure: str,
    *,
    stop_after_push: bool = False,
) -> Executed:
    checkout = Path(_worktrees(ws.root)[f"refs/heads/{prepared.source_ref}"])
    command = [
        str(checkout / "adlc"),
        "--use-lock-pin",
        "merge",
        ws.slug,
        "--execute",
        "--json",
        "--attempt-counted",
        "--continuation",
        invocation,
        "--source",
        prepared.source,
        "--target",
        prepared.target,
        "--open-failure",
        failure,
        "--summary",
        summary,
    ]
    if stop_after_push:
        command.append("--stop-after-push")
    from adlc import runtime

    with runtime.suspended(checkout, revalidate=False):
        result = heavy_run.run_holder(
            command, cwd=checkout, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
    sys.stderr.write(result.stderr)
    try:
        executed = Executed.from_json(result.stdout.strip().splitlines()[-1])
        if result.returncode != (1 if executed.retryable else 0):
            raise ValueError("candidate execution result and exit status disagree")
        return executed
    except (ValueError, TypeError, IndexError):
        raise StateError(
            f"candidate execution stopped (exit {result.returncode}) without a result",
            f"read back the delivery with `./adlc merge {ws.slug}` before retrying; the saved approval remains",
        ) from None


def complete(ws: Workspace, *, summary: str) -> list[str]:
    """Serialize completion capture and writes with late-note publication."""
    from adlc import coordination

    with coordination.coordination_lock(ws.directory / coordination.STATE_FILE):
        return _complete(ws, summary=summary)


def _delete_reset_refs(ws: Workspace) -> None:
    """Delete the merged feature's obsolete snapshots by their observed values."""
    prefix = f"refs/adlc/reset/{ws.slug}/"
    listed = _git(ws.root, "for-each-ref", "--format=%(refname) %(objectname)", prefix)
    if listed.returncode:
        raise StateError(
            f"cannot list reset snapshots: {listed.stderr.strip()}",
            "repair the Git error and repeat merge completion",
        )
    for line in listed.stdout.splitlines():
        ref, oid = line.split()
        # Delete the named ref even if a symbolic ref replaced the snapshot.
        deleted = _git(ws.root, "update-ref", "--no-deref", "-d", ref, oid)
        if deleted.returncode:
            raise StateError(
                f"cannot delete reset snapshot {ref}: {deleted.stderr.strip()}",
                "inspect the changed ref or Git error and repeat merge completion",
            )


def _complete(ws: Workspace, *, summary: str) -> list[str]:
    """Verify the merge, then post the completion on a linked feature.

    The delivery's last write and `./adlc task merged`, which a manual merge
    still needs, share this one home.
    """
    from adlc import retrospective

    commit = verified_merge(ws)
    _delete_reset_refs(ws)
    lines = [f"the merge is verified: {commit[:12]} contains the feature"]
    # The entries after the cutoff: the committed record cannot hold them,
    # and on a feature with no issue this result is their only reader.
    if not ws.state.get("task"):
        linear.capture_notes(ws)
        lines += [
            f"after the cutoff: {line}" for line in retrospective.pending_lines(ws)
        ]
        return [*lines, "Linear: not linked; nothing to post"]
    captured: list[dict[str, Any]] = []

    def report() -> tuple[str, list[dict[str, Any]]]:
        captured.extend(linear.capture_notes(ws))
        # The written sections and the entries after the cutoff are recorded
        # text, which `post_completion` refuses with a credential shape. The
        # end-report line and the execution report are generated text, and a
        # test case name can have a credential shape, so it is replaced there.
        generated = "\n".join(
            [
                retrospective.summary_line(ws.state),
                "",
                timeline.execution_report(
                    ws.state, kpi.collect(ws.root, ws.state, ws.path.parent)
                ),
            ]
        )
        rendered = "\n".join(
            [
                *retrospective.written_sections(ws),
                *retrospective.after_cutoff(ws, captured),
                linear.redact_secret_shaped(generated),
            ]
        )
        lines.extend(
            f"after the cutoff: {line}" for line in retrospective.pending_lines(ws)
        )
        return rendered, captured

    try:
        posted = linear.post_completion(
            linear.client(),
            ws,
            commit=commit,
            summary=summary,
            report=report,
        )
    except StateError as error:
        raise StateError(f"Linear: {error}", error.next_action) from None
    result = [*lines, *(f"Linear: {line}" for line in posted)]
    publication = linear.publish_notes(linear.client(), ws)
    if publication["status"] != "not-needed":
        result.append(
            "Observation publication: " + json.dumps(publication, ensure_ascii=True)
        )
    return result


# --- git ---------------------------------------------------------------------------


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=False
    )


def _rev(root: Path, ref: str) -> str:
    result = _git(root, "rev-parse", "--verify", "--quiet", ref)
    return result.stdout.strip() if result.returncode == 0 else ""


def _merge(root: Path, approved: Prepared) -> str:
    """The merge commit of exactly the approved source into exactly the
    approved target, created without a working tree.

    Its parents are the target and the source, in that order, and its tree is
    the source's: the prepare merged the target into the source, and
    `execute` checked the exact current pair, so that tree is the merge
    result the delivery check tested. Only an object is written; no
    ref holds it until the push.
    """
    created = _git(
        root,
        "commit-tree",
        f"{approved.source}^{{tree}}",
        "-p",
        approved.target,
        "-p",
        approved.source,
        "-m",
        f"Merge {approved.source_ref}",
    )
    if created.returncode != 0:
        raise StateError(
            f"`git commit-tree` failed (exit {created.returncode}):\n"
            + (created.stdout + created.stderr).strip(),
            "correct what git reported, then prepare again; nothing was pushed",
        )
    return created.stdout.strip()


def _fast_forward_local(root: Path, branch: str, merged: str) -> str:
    """Move the local `branch` to the pushed merge commit where Git does that
    as a fast-forward, and report what happened.

    The delivery is complete either way, because origin holds the merge. The
    local branch and its checkout are the operator's, so a refusal leaves
    them as they are: nothing is stashed, reset, deleted, or overwritten.
    """
    ref = f"refs/heads/{branch}"
    local = _rev(root, ref)
    if not local:
        return f"no local {branch} exists; nothing to fast-forward"
    worktree = _worktrees(root).get(ref)
    if worktree:
        # Git refuses a merge that is not a fast-forward, and one that would
        # change an uncommitted file. `--no-autostash` keeps that refusal when
        # the operator sets `merge.autoStash`: Git would otherwise stash the
        # edit, fast-forward, and apply the stash onto the new tree.
        moved = _git(
            Path(worktree), "merge", "--ff-only", "--no-autostash", "--quiet", merged
        )
    elif _is_ancestor(root, local, merged):
        # The old value refuses the update when the branch moved meanwhile.
        moved = _git(root, "update-ref", ref, merged, local)
    else:
        moved = None
    if moved is not None and moved.returncode == 0:
        return f"fast-forwarded the local {branch} to {merged[:12]}"
    return f"the local {branch} lags origin at {merged[:12]}; the delivery is complete"


class _NonFastForward(StateError):
    """A non-forced write lost a target race, after remote read-back."""


def _push(root: Path, sha: str, branch: str, recovery: str) -> str:
    """Push exactly `sha` to origin's `branch`, never forced: a push that is not
    a fast-forward is rejected by origin and stops the delivery."""
    refspec = f"{sha}:refs/heads/{branch}"
    pushed = _git(root, "push", "origin", refspec)
    if pushed.returncode != 0:
        observed, unread = _fetch(root, (branch,))
        if (
            not unread
            and observed.get(branch)
            and _is_ancestor(root, sha, observed[branch])
        ):
            return f"confirmed by read-back: {sha} is on origin/{branch}"
        detail = pushed.stdout + pushed.stderr
        rejection = ("[rejected]" in detail or "[remote rejected]" in detail) and any(
            reason in detail
            for reason in (
                "non-fast-forward",
                "fetch first",
                "failed to update ref",
                "cannot lock ref",
            )
        )
        error_type = _NonFastForward if rejection and not unread else StateError
        raise error_type(
            f"`git push origin {refspec}` failed (exit {pushed.returncode}):\n"
            + (pushed.stdout + pushed.stderr).strip(),
            recovery,
        )
    return f"pushed {sha} to origin/{branch}"


def _fetch(root: Path, names: tuple[str, ...]) -> tuple[dict[str, str], str]:
    """Fetch the named branches origin has: `{name: sha}` of those, and the
    problem when origin cannot be read.

    `git ls-remote` says which branches exist first, because one absent branch
    fails a whole `git fetch`, and an unpublished feature branch is ordinary.
    """
    listed = _git(root, "ls-remote", "origin", *(f"refs/heads/{n}" for n in names))
    if listed.returncode != 0:
        return {}, _unread("git ls-remote origin", listed)
    refs = {line.split("\t", 1)[-1] for line in listed.stdout.splitlines()}
    present = [name for name in names if f"refs/heads/{name}" in refs]
    if present:
        fetched = _git(
            root,
            "fetch",
            "--quiet",
            "--no-tags",
            "origin",
            *(f"+refs/heads/{n}:refs/remotes/origin/{n}" for n in present),
        )
        if fetched.returncode != 0:
            return {}, _unread("git fetch origin", fetched)
    return {name: _rev(root, f"refs/remotes/origin/{name}") for name in present}, ""


def _unread(command: str, result: subprocess.CompletedProcess[str]) -> str:
    detail = (result.stderr or result.stdout).strip().splitlines()
    return (
        f"`{command}` failed (exit {result.returncode})"
        + (f": {detail[-1]}" if detail else "")
        + "; the delivery state cannot be read from a remote the repository has "
        "not seen, so check the remote and the credential, then run the same "
        "command again"
    )


def _count(root: Path, revisions: str) -> int:
    counted = _git(root, "rev-list", "--count", revisions)
    return int(counted.stdout.strip()) if counted.returncode == 0 else 0


def _worktrees(root: Path) -> dict[str, str]:
    """`{branch ref: worktree path}` for every checkout of this repository."""
    output = _git(root, "worktree", "list", "--porcelain").stdout
    found: dict[str, str] = {}
    path = ""
    for line in output.splitlines():
        if line.startswith("worktree "):
            path = line.removeprefix("worktree ")
        elif line.startswith("branch ") and path:
            found[line.removeprefix("branch ")] = path
    return found


def _checkout_problems(checkout: Path, name: str) -> list[str]:
    problems: list[str] = []
    if _rev(checkout, "MERGE_HEAD"):
        problems.append(f"{name} {checkout} has a merge in progress")
    dirty = _git(checkout, "status", "--porcelain", "-uall").stdout.strip()
    if dirty:
        count = len(dirty.splitlines())
        problems.append(f"{name} {checkout} has {count} uncommitted change(s)")
    return problems


def _is_ancestor(root: Path, commit: str, of: str) -> bool:
    found = workspace.is_ancestor(root, commit, of)
    if found is None:
        raise StateError(
            "Git cannot prove delivery ancestry",
            "fetch the missing objects and retry; the saved answer remains",
        )
    return found


def _conflicts(root: Path, target: str, source: str) -> tuple[str, ...]:
    """The paths a merge would conflict on; Git writes only tree objects."""
    result = _git(
        root,
        "merge-tree",
        "--write-tree",
        "--name-only",
        "--no-messages",
        target,
        source,
    )
    if result.returncode == 0:
        return ()
    names = [line for line in result.stdout.splitlines()[1:] if line.strip()]
    return tuple(names) or ("(git merge-tree reported a conflict it did not name)",)


def _merge_target(checkout: Path, target: str, target_ref: str) -> None:
    """Merge the target into the feature branch: the merge candidate.

    `git merge-tree` found no conflict before this runs, so any failure here is
    a hook or a changed branch; the merge is aborted and the prepare stops.
    """
    message = f"Merge {target_ref} into the feature: the merge candidate"
    result = _git(checkout, "merge", "--no-ff", "-m", message, target)
    if result.returncode != 0:
        _git(checkout, "merge", "--abort")
        raise StateError(
            f"merging {target_ref} into the feature failed in {checkout}:\n"
            + (result.stdout + result.stderr).strip(),
            "correct what git or the hook reported, then prepare again",
        )


def _prepare_in_candidate(
    checkout: Path, slug: str, before: str, continuation: str = ""
) -> Prepared:
    """The prepare of the candidate this process just built, run by the
    candidate's own `./adlc`.

    This process loaded its modules from the feature branch before the
    merge, and the merge can change the files they read: a feature branch
    from before a change of `references/stops.yml` refused the merged file
    after a passing verification run, and left the run uncommitted (LT-118).
    A new process loads the candidate's code; the candidate is built, so its
    prepare merges nothing and runs every later step. This process counted
    the delivery attempt, so that one counts none.

    The candidate's verification run holds the machine-wide heavy-run lock in
    the candidate's process, so this process must never kill it: `run_holder`
    passes a termination signal on and waits for it, where `subprocess.run`
    would kill it and let the next heavy run start beside its tests.
    """
    command = [
        str(checkout / "adlc"),
        "--use-lock-pin",
        "merge",
        slug,
        "--json",
        "--attempt-counted",
    ]
    if continuation:
        # Read the Git delivery ref without `state.load`, because merging the
        # target into `checkout` can change `references/stops.yml` before the
        # candidate's own `./adlc` process takes over.
        _, record = _read_record(
            Workspace(root=checkout, slug=slug, path=checkout, state={})
        )
        command += [
            "--continuation",
            continuation,
            "--delivery-operation",
            record["invocation"]["operation"],
        ]
    try:
        from adlc import runtime

        with runtime.suspended(checkout, revalidate=False):
            result = heavy_run.run_holder(
                command,
                cwd=checkout,
                stdout=subprocess.PIPE,
                stderr=None,
                text=True,
            )
    except OSError as error:
        stopped = f"its own `./adlc` did not start: {error}"
    else:
        try:
            prepared = Prepared.from_json(result.stdout.strip().splitlines()[-1])
            if result.returncode != (
                0 if prepared.eligible or prepared.delivered else 1
            ):
                raise ValueError("candidate result and exit status disagree")
            return prepared
        except (IndexError, ValueError, TypeError, AttributeError):
            stopped = (
                f"its own `./adlc merge {slug}` stopped (exit {result.returncode}) "
                "without a prepare result; any output it wrote to stderr is above"
            )
    records = workspace.relative_workspace_dir(checkout, slug).as_posix()
    continuation = (
        _uncommitted_record_recovery(slug)
        if _changed(checkout, records)
        else f"run `./adlc merge {slug}`: it continues from the built candidate"
    )
    raise StateError(
        f"the merge candidate is built in {checkout}, but {stopped}",
        f"correct what it reported, then {continuation}; `git -C {checkout} reset "
        f"--hard {before} && {checkout}/adlc sync` undoes the candidate and "
        "restores the pre-candidate runtime when idle "
        "(or stages it until an active turn ends)",
    )


def _changed(checkout: Path, path: str) -> bool:
    """Whether `path` holds uncommitted changes in `checkout`."""
    return bool(_git(checkout, "status", "--porcelain", "-uall", "--", path).stdout)


def _uncommitted_record_recovery(slug: str) -> str:
    """The recovery of a verification run recorded and not committed. The
    completion commit refreshes its selected timeline; the next prepare
    refuses a dirty feature checkout and reuses a committed pass."""
    return (
        f"commit the record with `./adlc commit {slug} --message 'verify({slug}): record the reach "
        f"verification of the merge candidate'`, then run `./adlc merge {slug}`, "
        "which reuses a passing run instead of running it again"
    )


def _candidate_record_problems(checkout: Path, slug: str) -> list[str]:
    """The lines the merge candidate's own `./adlc validate` reports.

    A subprocess of the candidate's launcher, so the candidate's own code
    judges its records whichever checkout's code runs this prepare.
    """
    result = subprocess.run(
        [str(checkout / "adlc"), "--use-lock-pin", "validate", slug, "--all"],
        cwd=checkout,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return []
    lines = [line for line in result.stderr.splitlines() if line.strip()]
    return lines or [f"`./adlc validate` exited with status {result.returncode}"]


def _merge_run(checkout: Path, slug: str, target: str) -> verify.Report:
    return verify.run_for_merge(state.load(checkout, slug), target)


def _failed_delivery_problems(
    checkout: Path, runs: list[dict[str, Any]], report: verify.Report
) -> list[str]:
    """The problems of a failed delivery check, which stops the merge either way.

    Failed evidence never authorizes merge. A failed case that a valid base
    run proves failed the same way is cited with that run and directed to the
    selected target branch, because the feature did not cause it; every other failure,
    an unproved one included, stays a finding against the feature's code.
    """
    base = report.selection_baseline
    proved: list[str] = []
    stale: list[str] = []
    # A failed static check is the feature's own whatever its cases did.
    unproved = any(
        not check.passed and not check.skipped
        for check in report.checks
        if check.name not in ("tests", "collection")
    )
    moved = verify.tested_lines(checkout, report.tree_after)
    input_scopes: verify.BaseInputScopes = {}
    for suite, node, case in verify.failed_cases(report.suites):
        proof = verify.base_proof(
            runs, suite, node, base, root=checkout, input_scopes=input_scopes
        )
        verdict = verify.proof_verdict(case, proof, moved)
        if verdict.kind == "matches" and proof is not None:
            proved.append(f"{node} (base run {proof.seq} at {proof.commit[:12]})")
            continue
        unproved = True
        if verdict.kind == "stale" and proof is not None:
            stale.append(f"{node} (base run {proof.seq} at {proof.commit[:12]})")
    problems = verify._retry_stop_lines(report.suites, include_shared_detail=True)
    if proved:
        problems.append(
            "the reach verification of the merge candidate failed on case(s) that "
            "failed the same way at the base, so the failure came from the "
            "selected target branch: "
            + "; ".join(proved)
            + "; repair it on main, or merge main's repair into the feature "
            "branch, and prepare again"
        )
    if unproved or not proved:
        problems.append(
            "the reach verification of the merge candidate failed; record the "
            "failure as a finding against the code, fix it on the feature "
            "branch, and prepare again"
            + (
                f"; a stale base proof, which proves nothing for the current base "
                f"{base[:12]}: " + "; ".join(stale)
                if stale
                else ""
            )
        )
    return problems


def _incomplete_causes(report: verify.Report) -> list[str]:
    """Why a delivery check is incomplete: the reason it started no test, or
    each suite whose collection or execution did not complete."""
    skipped = [
        check.skipped
        for check in report.checks
        if check.name == "tests" and check.skipped
    ]
    owners = [
        f"{suite}: flaky-test owner publication is unconfirmed"
        for suite, value in report.suites.items()
        if any(
            verify.retry_passed(node, case, root=report.root)
            and verify.case_outcome(node, case, root=report.root) != "flaky"
            for node, case in value.get("cases", {}).items()
        )
    ]
    return [*verify.unfinished_delivery_work(report.suites), *skipped, *owners] or [
        f"{suite}: collection {value.get('collection')}, execution "
        f"{value.get('execution')}"
        for suite, value in report.suites.items()
        if value.get("collection") != "complete" or value.get("execution") != "complete"
    ]


def _summary(report: verify.Report) -> str:
    """One line for the prepare and the merge question: the run, its result,
    what the result states about the full regression, and each deferred suite."""
    verdict = (
        "INCOMPLETE"
        if report.scope != "final" or report.final_result == "incomplete"
        else (
            "FAILED"
            if not report.passed
            else "passed" if report.one_tree else "passed on no single known tree"
        )
    )
    seq = report.reused_from if report.reused_from is not None else report.seq
    reused = ", reused" if report.reused_from is not None else ""
    regression = kpi.regression_words(report.final_result, report.selection_mode)
    return "; ".join(
        [
            f"run {seq} {verdict} at {report.finished} on {report.head[:12]} "
            f"({report.test_group}, {report.selection_mode}{reused})",
            *([regression] if regression else []),
            *kpi.deferred_lines(report.suites),
            *kpi.deferred_browser_lines(
                [verify._check_to_dict(check) for check in report.checks]
            ),
        ]
    )


def verified_merge(ws: Workspace) -> str:
    """Origin's selected target branch head that contains the closed feature, failing
    closed.

    The task's completion is posted only for a merge that happened: the close
    entry's `base_commit` must be an ancestor of origin's selected target branch as
    fetched here, and a missing value, an unreadable origin, an unanswerable
    check, or a failing one refuses. The local selected target branch is not read: it
    can lag origin after a delivery that could not fast-forward it.
    """
    closed = execution.close_entry(ws.state)
    if closed is None or ws.state.get("status") != "closed":
        raise StateError(
            "no terminal close entry: the merge is verified after `close` wrote its entry",
            f"run the close stage first: `./adlc begin close {ws.slug} --tool <tool>`",
        )
    sha = str(closed.get("base_commit") or "")
    if len(sha) < 7 or sha == "unknown":
        raise StateError(
            f"the close entry's base_commit {sha!r} is not a commit",
            "correct the record before verifying the merge",
        )
    try:
        branch = workspace.selected_branch_name(ws.root, ws.state)
    except ValueError as error:
        raise StateError(
            str(error), "fetch the selected remote branch and retry"
        ) from None
    remote, unread = _fetch(ws.root, (branch,))
    if unread:
        raise StateError(
            unread,
            "check the remote and the credential, then run the same command again",
        )
    head = remote.get(branch, "")
    if not head:
        raise StateError(
            f"origin has no {branch} branch: the feature is not merged",
            "check the remote, then run the same command again",
        )
    ancestry = workspace.is_ancestor(ws.root, sha, head)
    if ancestry is None:
        raise StateError(
            f"git cannot say whether {sha[:7]} is an ancestor of origin/{branch}",
            f"run `git fetch origin {branch}`, then run the same command again",
        )
    if not ancestry:
        raise StateError(
            f"{sha[:7]} is not an ancestor of origin/{branch}: the feature is not "
            "merged",
            "merge the feature branch, then run the same command again",
        )
    publication = _read_record(ws)[1].get("publication")
    if publication:
        commit = publication["commit"]
        if publication["target_ref"] != branch or publication[
            "destination"
        ] != _destination(ws.root):
            raise StateError(
                "publication destination conflicts with the feature",
                "retain the saved destination and repair the conflicting remote configuration",
            )
        tree, parents = _commit_shape(ws.root, commit)
        if parents != [publication["target"], publication["source"]] or tree != _rev(ws.root, f"{publication['source']}^{{tree}}"):
            raise StateError("the saved publication differs from its generated merge", "preserve the publication record and repair its commit proof")
        if (
            not workspace.is_ancestor(ws.root, sha, publication["source"])
            or not workspace.is_ancestor(ws.root, publication["source"], commit)
            or not workspace.is_ancestor(ws.root, commit, head)
        ):
            raise StateError(
                "the saved publication does not prove delivery of the closed feature",
                "fetch the publication objects and resolve the missing ancestry",
            )
        if not publication["confirmed"]:
            _save_record(
                ws, "publication", publication={**publication, "confirmed": True}
            )
        return commit
    from adlc import retrospective

    # Historical and manual deliveries have no publication event. Find their
    # integration on the ancestry path rather than substituting a later tip.
    merged = retrospective.merge_instant(ws.root, sha, feature=ws.state)
    if not merged:
        raise StateError(
            "the integration commit cannot be identified",
            "fetch the target history and retry completion",
        )
    return merged[0]
