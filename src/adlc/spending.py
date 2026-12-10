"""Feature-wide spending, retained across stage runs and resets.

A paid run starts with the available dollars as its stop amount and no
calculated maximum. The local stack reads its share of the stop from a file
and refuses model calls once the recorded cost reaches it; each other paid
tool keeps its own execution ceiling. Ended runs count their actual cost.
Historical stage authorizations remain evidence and grant no new authority.
"""

from __future__ import annotations

import copy
import ipaddress
import json
import os
import re
import tomllib
import urllib.parse
from decimal import Context, Decimal, DecimalException, Inexact, Rounded
from pathlib import Path
from typing import Any, NoReturn

from adlc.state import StateError, Workspace

STAGES = ("implement", "accept", "resolve")
METERS = ("units", "calls", "usd")
KINDS = ("acceptance", "proposal", "persona", "instruction", "external")
QUESTION_PREFIX = "paid-run:"
ITEM_KEYS = ("id", "account", "target", "units", "calls", "usd")
ITEM_ID = re.compile(r"^(?=.{1,64}$)[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
DECISION_ID = re.compile(r"^D[1-9][0-9]*$")
PAID_RUN_ID = re.compile(r"^P[1-9][0-9]*$")
RUN_KEYS = (
    "id",
    "authorization",
    "run",
    "item",
    "account",
    "target",
    "reserved",
    "started",
    "ended",
    "actual",
    "unknown",
)
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1"})
SPENDING_CONTEXT = Context(prec=256, traps=[Inexact, Rounded])


def _caller(message: str, next_action: str = "") -> NoReturn:
    raise StateError(message, next_action)


def _operator(message: str, next_action: str) -> NoReturn:
    raise StateError(message, next_action, "paid-run")


def _dollars(value: Any, name: str, *, bounded: bool = True) -> Decimal:
    try:
        if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
            raise ValueError
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0:
            raise ValueError
        parts = amount.as_tuple()
        if bounded and (len(parts.digits) > 64 or not -64 <= int(parts.exponent) <= 64):
            raise ValueError
    except (ValueError, DecimalException):
        _caller(
            f"{name} must be finite, non-negative USD with at most 64 coefficient digits and an exponent from -64 through 64"
        )
    return amount


def _stored_dollars(value: Any, name: str) -> Decimal:
    amount = _dollars(value, name, bounded=False)
    parts = amount.as_tuple()
    digits = list(parts.digits)
    exponent = int(parts.exponent)
    while len(digits) > 1 and digits[-1] == 0:
        digits.pop()
        exponent += 1
    # Fixed-point serialization expands accepted positive exponents. Check
    # that the value still has a representation inside the supplied bounds.
    if amount and (exponent < -64 or len(digits) + max(0, exponent - 64) > 64):
        _caller(f"{name} exceeds the retained spending amount bounds")
    return amount


def _text(value: Decimal) -> str:
    text = format(value, "f")
    return (text.rstrip("0").rstrip(".") if "." in text else text) if value else "0"


def _add(left: Decimal, right: Decimal) -> Decimal:
    try:
        return SPENDING_CONTEXT.add(left, right)
    except DecimalException:
        _caller(
            "spending arithmetic exceeds the exact precision-256 context; no amount was rounded or written"
        )


def _sum(values: Any) -> Decimal:
    result = Decimal(0)
    for value in values:
        result = _add(result, value)
    return result


def _subtract(left: Decimal, right: Decimal) -> Decimal:
    return _add(left, right.copy_negate())


def configured_budget() -> Decimal:
    path = (
        Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        / "adlc"
        / "budget.toml"
    )
    try:
        with path.open("rb") as source:
            value = tomllib.load(source, parse_float=Decimal)["feature_budget_usd"]
    except FileNotFoundError:
        return Decimal(50)
    except (OSError, ValueError, KeyError) as error:
        _caller(
            f"cannot read feature_budget_usd from {path}: {error}",
            "the caller must repair the configuration before starting paid work",
        )
    if type(value) not in (int, Decimal):
        _caller(
            f"feature_budget_usd in {path} must be an integer or decimal, not a boolean or string"
        )
    return _dollars(value, f"feature_budget_usd in {path}")


def _count(text: str, name: str) -> int:
    try:
        value = int(text)
    except (TypeError, ValueError):
        _caller(f"{name} must be a whole number, got {text!r}")
    if value < 0:
        _caller(f"{name} must not be negative, got {value}")
    return value


def _host(target: Any) -> str | None:
    if not isinstance(target, str) or not target or any(c.isspace() for c in target):
        return None
    try:
        parts = urllib.parse.urlsplit(target)
        return parts.hostname if parts.scheme in ("http", "https") else None
    except ValueError:
        return None


def _target_problem(target: Any) -> str:
    host = _host(target)
    if host is None:
        return f"target {target!r} must be an http or https URL of the local stack"
    if host not in LOOPBACK_HOSTS:
        return f"target {target!r} is not on localhost or 127.0.0.1; remote work needs separate authority"
    return ""


def _is_loopback_host(host: str) -> bool:
    normalized = host.rstrip(".").lower()
    if normalized in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def _external_target_problem(target: Any) -> str:
    if not isinstance(target, str) or not target or any(c.isspace() for c in target):
        return f"target {target!r} must be an https URL of an external provider"
    try:
        parts = urllib.parse.urlsplit(target)
        _ = parts.port
    except ValueError:
        return f"target {target!r} must be a valid https URL of an external provider"
    if parts.scheme.lower() != "https" or not parts.hostname:
        return f"target {target!r} must be an https URL of an external provider"
    if (
        parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        return f"target {target!r} must omit credentials, query parameters, and fragments"
    if _is_loopback_host(parts.hostname):
        return f"target {target!r} is a loopback host; local stack work uses acceptance, proposal, or persona"
    return ""


def _account_problem(account: Any) -> str:
    if (
        not isinstance(account, str)
        or not account.strip()
        or "\n" in account
        or len(account) > 200
    ):
        return "an Account is one non-empty line of at most 200 characters"
    return ""


def _identity_problems(entry: dict[str, Any]) -> list[str]:
    if entry.get("kind") not in KINDS:
        return ["kind must be acceptance, proposal, persona, instruction, or external"]
    if entry["kind"] == "instruction":
        if (
            entry.get("account")
            or entry.get("target")
            or not all(
                isinstance(entry.get(k), str) and entry[k].strip()
                for k in ("harness", "model")
            )
        ):
            return [
                "an instruction run requires harness and model, with no Account or stack target; relabeling stack work grants no authority"
            ]
    elif entry["kind"] == "external":
        if (
            entry.get("account")
            or entry.get("harness")
            or entry.get("model")
            or _external_target_problem(entry.get("target"))
        ):
            return [
                "an external run requires an https non-loopback target, with no Account or harness/model identity: "
                + (
                    _external_target_problem(entry.get("target"))
                    or "unexpected Account, harness, or model"
                )
            ]
    elif (
        entry.get("harness")
        or entry.get("model")
        or _account_problem(entry.get("account"))
        or _target_problem(entry.get("target"))
    ):
        return [
            "a stack run requires an Account and a loopback target, with no harness/model identity: "
            + (
                _target_problem(entry.get("target"))
                or _account_problem(entry.get("account"))
            )
        ]
    return []


def _run_rows(record: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {
        row["seq"]: row
        for row in record.get("execution") or []
        if isinstance(row, dict)
        and row.get("kind") in ("run", "abandoned")
        and type(row.get("seq")) is int
    }


def lineage(record: dict[str, Any], seq: Any) -> tuple[list[int], bool]:
    rows, seen = _run_rows(record), []
    current = seq
    while type(current) is int and current in rows:
        if current in seen:
            return seen, True
        seen.append(current)
        current = rows[current].get("replaces")
    return seen, False


def _open_run(record: dict[str, Any]) -> dict[str, Any] | None:
    from adlc import lifecycle

    return lifecycle.open_run(record)


def _binding(decision: Any) -> dict[str, Any] | None:
    return (
        decision["spending"]
        if isinstance(decision, dict) and isinstance(decision.get("spending"), dict)
        else None
    )


def _decision(record: dict[str, Any], identifier: Any) -> dict[str, Any]:
    return next(
        (
            d
            for d in record.get("decisions") or []
            if isinstance(d, dict) and d.get("id") == identifier
        ),
        {},
    )


def _paid_runs(record: dict[str, Any]) -> list[dict[str, Any]]:
    runs = record.get("paid_runs") or []
    return [r for r in runs if isinstance(r, dict)] if isinstance(runs, list) else []


def _stage_run(ws: Workspace) -> dict[str, Any]:
    run = _open_run(ws.state)
    if run is None or run.get("stage") not in STAGES:
        _caller(
            "paid work belongs to an open implement, accept, or resolve stage run",
            f"open the eligible stage run with `./adlc begin <implement|accept|resolve> {ws.slug} --tool <tool>` first",
        )
    return run


def _grants(record: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        d
        for d in record.get("decisions") or []
        if "additional_usd" in (_binding(d) or {})
    ]


def _accounted(entry: dict[str, Any]) -> Decimal:
    if entry.get("ended") is None:
        return _stored_dollars(entry["reserved"]["usd"], "stop")
    return _stored_dollars(entry["actual"]["usd"], "actual")


def totals(
    record: dict[str, Any], configured: Decimal | None = None
) -> dict[str, Decimal]:
    configured = configured_budget() if configured is None else configured
    grants = _sum(
        _stored_dollars(d["spending"]["additional_usd"], "grant")
        for d in _grants(record)
    )
    runs = _paid_runs(record)
    known = _sum(
        _stored_dollars(r["actual"]["usd"], "actual")
        for r in runs
        if r.get("ended") is not None
        and not (
            "authorization" in r
            and "usd" in r.get("unknown", [])
            and not isinstance(r["actual"]["usd"], str)
        )
    )
    accounted = _sum(_accounted(r) for r in runs)
    outstanding = _sum(
        _accounted(r)
        for r in runs
        if r.get("ended") is None or "usd" in r.get("unknown", [])
    )
    return {
        "configured": configured,
        "grants": grants,
        "known": known,
        "outstanding": outstanding,
        "accounted": accounted,
        "available": _subtract(_add(configured, grants), accounted),
    }


def authorization(
    ws: Workspace,
    *,
    question: str,
    decision: str,
    additional_usd: str,
    default_accepted: bool,
) -> dict[str, Any]:
    from adlc import linear

    run = _stage_run(ws)
    linear.refuse_secret_shaped(decision, "--decision")
    pending = next(
        (q for q in ws.state.get("open_questions") or [] if q.get("id") == question),
        None,
    )
    if (
        pending is None
        or pending.get("class") != "product"
        or pending.get("stage") != run["stage"]
        or not str(pending.get("question", "")).startswith(QUESTION_PREFIX)
    ):
        _caller(
            "an increase requires an open paid-run: product question of this eligible stage"
        )
    if (
        not decision.strip()
        or decision.strip().lower() == "explain"
        or default_accepted
    ):
        _caller(
            "an increase requires a substantive affirmative answer and --default-accepted false; do not increase is the default"
        )
    amount = _dollars(additional_usd, "--additional-usd")
    if amount == 0:
        _caller("--additional-usd must be positive")
    return {"run": run["seq"], "additional_usd": _text(amount)}


def _stop_file_path(ws: Workspace) -> Path | None:
    from adlc import config

    spending_cfg = config.load_config(ws.root).spending
    if spending_cfg is None or spending_cfg.stop_file is None:
        return None
    return ws.root / spending_cfg.stop_file


def _write_stop(
    ws: Workspace, identifier: str, instant: str, stop: Decimal, outside: Decimal
) -> None:
    path = _stop_file_path(ws)
    if path is None:
        return
    body = {
        "paid_run": identifier,
        "stop_usd": _text(_subtract(stop, outside)),
        "started": instant,
        "run_stop_usd": _text(stop),
        "outside_usd": _text(outside),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(body) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    except OSError as error:
        _caller(f"cannot write the stack stop file {path}: {error}")


def clear_stop(ws: Workspace, identifier: str) -> list[str]:
    """Delete the stop file of an ended run once its record is saved.

    A file of another run stays.
    Non-stack runs (`instruction`, `external`) never touch the stack stop file.
    A file that cannot be deleted stays, and the stack keeps refusing until the
    next stack start replaces it, so the message names that state."""
    entry = next(
        (r for r in _paid_runs(ws.state) if r.get("id") == identifier),
        None,
    )
    if entry is not None and entry.get("kind") in ("instruction", "external"):
        return []
    path = _stop_file_path(ws)
    if path is None:
        return []
    try:
        named = json.loads(path.read_text(encoding="utf-8")).get("paid_run")
    except FileNotFoundError:
        return []
    except (OSError, ValueError, AttributeError):
        named = identifier  # An unreadable stop would refuse every call.
    if named != identifier:
        return []
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        return [
            f"{identifier} ended, but the stack stop file {path} stays: {error}; "
            "the stack refuses model calls until the next stack start replaces it"
        ]
    return []


def start(
    ws: Workspace,
    instant: str,
    *,
    item_id: str,
    kind: str,
    basis: str,
    units: str,
    calls: str,
    outside_usd: str = "0",
    account: str = "",
    target: str = "",
    harness: str = "",
    model: str = "",
) -> list[str]:
    from adlc import linear

    run = _stage_run(ws)
    for value, argument in (
        (basis, "--basis"),
        (account, "--account"),
        (target, "--target"),
        (harness, "--harness"),
        (model, "--model"),
    ):
        linear.refuse_secret_shaped(value, argument)
    identity = {
        "kind": kind,
        **(
            {"harness": harness, "model": model}
            if kind == "instruction"
            else {"target": target}
            if kind == "external"
            else {"account": account, "target": target}
        ),
    }
    problems = _identity_problems(
        {
            "kind": kind,
            "account": account,
            "target": target,
            "harness": harness,
            "model": model,
        }
    )
    if problems:
        _caller("; ".join(problems))
    if not ITEM_ID.fullmatch(item_id) or not basis.strip():
        _caller(
            "--item must be a lowercase kebab name of at most 64 characters and --basis must explain the run"
        )
    stack = kind not in ("instruction", "external")
    outside = _dollars(outside_usd, "--outside-usd") if stack else Decimal(0)
    reserved = {
        "units": _count(units, "--units"),
        "calls": _count(calls, "--calls"),
    }
    entries = ws.state.setdefault("paid_runs", [])
    open_run = next((r for r in entries if r.get("ended") is None), None)
    if open_run is not None:
        _caller(
            f"{open_run['id']} is still open and holds the available dollars as its stop",
            f"run `./adlc spend end {ws.slug} {open_run['id']}` with the cost the run had before another start",
        )
    budget = totals(ws.state)
    stop = budget["available"]
    if stop <= 0:
        _operator(
            f"no dollars are available to start {item_id} {identity}, ceilings {reserved}; "
            + "; ".join(f"{key} ${_text(value)}" for key, value in budget.items()),
            "ask a paid-run: product question that names the work that remains, with do not increase as the default; retain its wait and record an affirmative answer with `./adlc spend authorize` before another start",
        )
    if outside > stop:
        _caller(
            f"--outside-usd ${_text(outside)} is above the stop ${_text(stop)}",
            "lower the dollar ceilings of the tools that the stack does not record, so that they fit within the stop",
        )
    identifier = f"P{max((int(r['id'][1:]) for r in entries), default=0) + 1}"
    if stack:
        _write_stop(ws, identifier, instant, stop, outside)
    entries.append(
        {
            "id": identifier,
            "run": run["seq"],
            "item": item_id,
            **identity,
            "basis": basis,
            "budget_at_start": {
                "configured_usd": _text(budget["configured"]),
                "increases": [d["id"] for d in _grants(ws.state)],
                "accounted_usd": _text(budget["accounted"]),
            },
            "reserved": {**reserved, "usd": _text(stop)},
            "started": instant,
            "ended": None,
            "actual": None,
            "unknown": [],
        }
    )
    return [
        f"started {identifier} ({item_id}): stop ${_text(stop)}"
        + (
            f"; outside ceilings ${_text(outside)}; stack share ${_text(_subtract(stop, outside))}"
            if stack
            else "; the tool ceilings take the whole stop"
        )
    ]


def end(
    ws: Workspace,
    instant: str,
    identifier: str,
    *,
    units: str | None,
    calls: str | None,
    usd: str | None,
    unknown: list[str] | None = None,
    evidence: str = "",
) -> list[str]:
    from adlc import linear

    _stage_run(ws)
    linear.refuse_secret_shaped(evidence, "--evidence")
    entry = next((r for r in _paid_runs(ws.state) if r.get("id") == identifier), None)
    if entry is None:
        _caller(f"{identifier} is not a paid run of this feature")
    if entry.get("ended") is not None:
        _caller(f"{identifier} already ended at {entry['ended']}")
    values = {"units": units, "calls": calls, "usd": usd}
    actual = {
        m: (
            (_text(_dollars(v, "--usd")) if m == "usd" else _count(v, f"--{m}"))
            if v is not None
            else ("0" if m == "usd" and "authorization" not in entry else 0)
        )
        for m, v in values.items()
    }
    incomplete = [m for m, v in values.items() if v is None or m in (unknown or [])]
    # New settlements use decimal strings even for historical starts, so a
    # reported lower bound stays distinct from the old reservation placeholder.
    actual["usd"] = str(actual["usd"])
    entry.update(actual=actual, unknown=incomplete, ended=instant)
    if evidence:
        entry["evidence"] = evidence
    return [
        f"ended {identifier}: actual {actual}; unknown {incomplete}; accounted ${_text(_accounted(entry))}"
    ]


def unended(record: dict[str, Any]) -> list[str]:
    run = _open_run(record)
    chain = lineage(record, run.get("seq"))[0] if run else []
    return [
        str(r["id"])
        for r in _paid_runs(record)
        if r.get("ended") is None and r.get("run") in chain
    ]


def retain_spending(record: dict[str, Any], snapshot: dict[str, Any]) -> None:
    """Restore the spending closure from the reset's existing Git snapshot."""
    paid = _paid_runs(snapshot)
    decisions = [d for d in snapshot.get("decisions") or [] if _binding(d)]
    if not paid and not decisions:
        return
    record["paid_runs"] = copy.deepcopy(paid)
    # Retain grant and historical authorization IDs and their question anchors;
    # the next counters remain above every reference kept by spending.
    existing_decisions = {d["id"] for d in record.get("decisions") or []}
    record.setdefault("decisions", []).extend(
        copy.deepcopy(d) for d in decisions if d["id"] not in existing_decisions
    )
    seqs = {r["run"] for r in paid} | {d["spending"]["run"] for d in decisions}
    for seq in list(seqs):
        seqs.update(lineage(snapshot, seq)[0])
    existing = {r["seq"]: r for r in record.get("execution") or []}
    for seq in seqs:
        row = _run_rows(snapshot).get(seq)
        if row is not None and seq not in existing:
            retained = copy.deepcopy(row)
            if retained["kind"] == "run":
                retained["kind"] = "abandoned"
                retained["ended"] = None
            record.setdefault("execution", []).append(retained)
    record["execution"].sort(key=lambda row: row["seq"])


# Historical stage authorizations are validated without providing new authority.


def _cents(value: Any) -> int:
    """Replay historical cent-based starts; feature accounting stays exact."""
    return round(float(value) * 100)


def _amounts(meters: dict[str, Any]) -> dict[str, int]:
    """The meters of historical stage-authorized starts."""
    return {
        "units": int(meters["units"]),
        "calls": int(meters["calls"]),
        "usd": _cents(meters["usd"]),
    }


def _shown(meters: dict[str, Any]) -> str:
    return _shown_cents(_amounts(meters))


def _shown_cents(amounts: dict[str, int]) -> str:
    return (
        f"{amounts['units']} units, {amounts['calls']} calls, "
        f"${amounts['usd'] / 100:.2f}"
    )


def _group(record: dict[str, Any], identifier: str) -> set[str]:
    """The authorization `identifier` and every authorization `extends` links
    to it, in either direction."""

    def root(name: str) -> str:
        seen: set[str] = set()
        while name not in seen:
            seen.add(name)
            parent = (_binding(_decision(record, name)) or {}).get("extends")
            if not isinstance(parent, str) or not _binding(_decision(record, parent)):
                return name
            name = parent
        return name

    target = root(identifier)
    return {
        str(d["id"])
        for d in record.get("decisions") or []
        if _binding(d) and root(str(d.get("id"))) == target
    }


def _counted(run: dict[str, Any], at: str | None = None) -> dict[str, int]:
    """What a paid run counts against its total: the actual spend once ended,
    else the reservation. With `at`, as `spend start` saw it at that instant;
    a run that ended in the same second counts the smaller of the two."""
    reserved = _amounts(run["reserved"])
    ended, actual = run.get("ended"), run.get("actual")
    if ended is None or not isinstance(actual, dict):
        return reserved
    spent = _amounts(actual)
    if at is None or ended < at:
        return spent
    if ended == at:
        return {m: min(spent[m], reserved[m]) for m in METERS}
    return reserved


def _spent(runs: list[dict[str, Any]], at: str | None = None) -> dict[str, int]:
    found = {m: 0 for m in METERS}
    for run in runs:
        for meter, value in _counted(run, at).items():
            found[meter] += value
    return found


def _meters_problems(value: Any, where: str) -> list[str]:
    if not isinstance(value, dict) or set(value) != set(METERS):
        return [f"{where} needs exactly units, calls, and usd"]
    if any(type(value[m]) is not int or value[m] < 0 for m in ("units", "calls")):
        return [f"{where} units and calls must be non-negative whole numbers"]
    try:
        _stored_dollars(value["usd"], where)
    except StateError as error:
        return [str(error)]
    return []


def binding_problems(record: dict[str, Any], decision: dict[str, Any]) -> list[str]:
    where = f"decision {decision.get('id')} spending"
    binding = decision.get("spending")
    if isinstance(binding, dict) and "additional_usd" in binding:
        return _grant_problems(record, decision)
    if (
        not isinstance(binding, dict)
        or not {"run", "total", "items"} <= set(binding)
        or set(binding) - {"run", "extends", "total", "items"}
    ):
        return [f"{where} needs run, total, items, and an optional extends"]
    found: list[str] = []
    if (
        decision.get("decided_by") != "user"
        or decision.get("class") != "product"
        or decision.get("stage") not in STAGES
        or not str(decision.get("question") or "").startswith(QUESTION_PREFIX)
    ):
        found.append(
            f"{where} must be the operator's `paid-run:` product decision of an "
            "implement, accept, or resolve stage run"
        )
    if type(binding["run"]) is not int or binding["run"] < 1:
        found.append(f"{where}.run must name the stage-run row")
    else:
        row = _run_rows(record).get(binding["run"])
        if row is not None and row.get("stage") != decision.get("stage"):
            found.append(f"{where}.run names a row of another stage")
    if "extends" in binding:
        decisions = record.get("decisions") or []
        before = {
            d.get("id") for d in decisions[: decisions.index(decision)] if _binding(d)
        }
        if binding["extends"] not in before:
            found.append(f"{where}.extends must name an earlier spending decision")
    found += _meters_problems(binding["total"], f"{where}.total")
    items = binding["items"]
    if not isinstance(items, list) or not items:
        return [*found, f"{where}.items must list at least one run"]
    names: set[str] = set()
    for index, listed in enumerate(items):
        at = f"{where}.items[{index}]"
        if not isinstance(listed, dict) or set(listed) != set(ITEM_KEYS):
            found.append(f"{at} needs exactly {', '.join(ITEM_KEYS)}")
            continue
        if not isinstance(listed["id"], str) or not ITEM_ID.fullmatch(listed["id"]):
            found.append(f"{at}.id must be a lowercase kebab name")
        elif listed["id"] in names:
            found.append(f"{at}.id {listed['id']!r} is listed twice")
        else:
            names.add(listed["id"])
        if _account_problem(listed["account"]):
            found.append(f"{at}: {_account_problem(listed['account'])}")
        if _target_problem(listed["target"]):
            found.append(f"{at}: {_target_problem(listed['target'])}")
        found += _meters_problems({m: listed[m] for m in METERS}, f"{at} ceilings")
    return found


def _legacy_paid_run_problems(
    record: dict[str, Any], entry: dict[str, Any], index: int
) -> list[str]:
    from adlc import execution

    where = f"paid_runs[{index}]"
    if set(entry) - {"evidence"} != set(RUN_KEYS):
        return [f"{where} needs exactly {', '.join(RUN_KEYS)}"]
    if not isinstance(entry["id"], str) or not PAID_RUN_ID.fullmatch(entry["id"]):
        return [f"{where}.id must be P<n>"]
    where = f"paid run {entry['id']}"
    found = _meters_problems(entry["reserved"], f"{where}.reserved")
    found += execution._instant_problems(entry["started"], f"{where}.started")
    if found:
        return found
    if entry["ended"] is None:
        if entry["actual"] is not None or entry["unknown"] != []:
            found.append(f"{where} has an actual spend but no end")
    else:
        found += execution._instant_problems(entry["ended"], f"{where}.ended")
        if not found and entry["ended"] < entry["started"]:
            found.append(f"{where} ends before it starts")
        found += _meters_problems(entry["actual"], f"{where}.actual")
        unknown = entry["unknown"]
        if (
            not isinstance(unknown, list)
            or len(set(map(str, unknown))) != len(unknown)
            or not set(unknown) <= set(METERS)
        ):
            found.append(f"{where}.unknown must list distinct meters")
        elif (
            not found
            and not isinstance(entry["actual"]["usd"], str)
            and any(
                _amounts(entry["actual"])[m] != _amounts(entry["reserved"])[m]
                for m in unknown
            )
        ):
            found.append(f"{where} counts an unknown meter below its reservation")
    if type(entry["run"]) is not int or entry["run"] < 1:
        found.append(f"{where}.run must name the stage-run row")
    if _target_problem(entry["target"]):
        found.append(f"{where}: {_target_problem(entry['target'])}")
    decision = _decision(record, entry["authorization"])
    binding = _binding(decision)
    if not DECISION_ID.fullmatch(str(entry["authorization"])) or binding is None:
        return [*found, f"{where} names no spending authorization"]
    listed = next(
        (
            i
            for i in binding.get("items") or []
            if isinstance(i, dict) and i.get("id") == entry["item"]
        ),
        None,
    )
    if listed is None or (listed.get("account"), listed.get("target")) != (
        entry["account"],
        entry["target"],
    ):
        found.append(
            f"{where} is not a listed run of {entry['authorization']} with its "
            "Account and target"
        )
    elif binding_problems(record, decision):
        return found  # The binding's own problems are reported once, above.
    elif any(_amounts(entry["reserved"])[m] > _amounts(listed)[m] for m in METERS):
        found.append(f"{where} reserves more than its listed ceiling")
    # While the run row exists, it and the authorization share one stage-run
    # chain; after `finish` deletes the row, the authorization is the link.
    if type(entry["run"]) is int and entry["run"] in _run_rows(record):
        chain, _cycle = lineage(record, entry["run"])
        if binding.get("run") not in chain:
            found.append(f"{where} uses {entry['authorization']} of another stage run")
    return found


def record_problems(record: dict[str, Any]) -> list[str]:
    """Check the bindings, the paid runs, and that each start fitted its total."""
    if any(
        not isinstance(record.get(key) or [], list)
        or any(not isinstance(row, dict) for row in record.get(key) or [])
        for key in ("execution", "decisions")
    ):
        return []  # The existing shape validators report these malformed lists.
    found: list[str] = []
    for decision in record.get("decisions") or []:
        if "spending" in decision:
            found += binding_problems(record, decision)
    for seq in _run_rows(record):
        if lineage(record, seq)[1]:
            found.append(f"execution row {seq}: `replaces` forms a cycle")
            break
    runs = record.get("paid_runs")
    if runs is None:
        return found
    if not isinstance(runs, list) or any(not isinstance(r, dict) for r in runs):
        return [*found, "paid_runs must be a list of mappings"]
    names: set[str] = set()
    for index, entry in enumerate(runs):
        found += _paid_run_problems(record, entry, index)
        if str(entry.get("id")) in names:
            found.append(f"paid run {entry.get('id')} is recorded twice")
        names.add(str(entry.get("id")))
    if found:
        return found
    return _replay_problems(record, runs)


def _replay_problems(record: dict[str, Any], runs: list[dict[str, Any]]) -> list[str]:
    """Each start, replayed in start order, fitted the total of the
    authorization it named, as `spend start` checked it."""
    found: list[str] = []
    ordered = sorted(runs, key=lambda r: int(r["id"][1:]))
    for position, entry in enumerate(ordered):
        if "authorization" not in entry:
            continue
        group = _group(record, entry["authorization"])
        earlier = [r for r in ordered[:position] if r.get("authorization") in group]
        limit = _amounts(_decision(record, entry["authorization"])["spending"]["total"])
        spent = _spent(earlier, entry["started"])
        asked = _amounts(entry["reserved"])
        over = [m for m in METERS if spent[m] + asked[m] > limit[m]]
        if over:
            found.append(
                f"paid run {entry['id']} reserves past the total of "
                f"{entry['authorization']} on {', '.join(over)}"
            )
    return found


def _grant_problems(record: dict[str, Any], decision: dict[str, Any]) -> list[str]:
    binding = decision["spending"]
    where = f"decision {decision.get('id')} spending"
    text = str(decision.get("question") or "")
    if set(binding) != {"run", "additional_usd"}:
        return [f"{where} needs run and additional_usd"]
    if (
        decision.get("decided_by") != "user"
        or decision.get("class") != "product"
        or decision.get("stage") not in STAGES
        or not re.match(r"^\[Q[1-9][0-9]*\] paid-run:", text)
    ):
        return [
            f"{where} must bind an answered paid-run: product question to the user in an eligible stage"
        ]
    row = _run_rows(record).get(binding["run"]) if type(binding["run"]) is int else None
    if (
        type(binding["run"]) is not int
        or binding["run"] < 1
        or (row is not None and row.get("stage") != decision["stage"])
    ):
        return [f"{where}.run must name the matching stage run"]
    try:
        if (
            not isinstance(binding["additional_usd"], str)
            or _stored_dollars(binding["additional_usd"], where) <= 0
        ):
            return [f"{where}.additional_usd must be a positive decimal string"]
    except StateError as error:
        return [str(error)]
    question = text.split("]", 1)[0]
    if (
        sum(
            str(d.get("question", "")).startswith(question + "]")
            for d in _grants(record)
        )
        != 1
    ):
        return [f"{where} duplicates a question's increase"]
    return []


def _new_meters_problems(value: Any, where: str) -> list[str]:
    if not isinstance(value, dict) or set(value) != set(METERS):
        return [f"{where} needs exactly units, calls, and usd"]
    if any(type(value[m]) is not int or value[m] < 0 for m in ("units", "calls")):
        return [f"{where} units and calls must be non-negative whole numbers"]
    try:
        if not isinstance(value["usd"], str):
            return [f"{where} usd must be a decimal string"]
        _stored_dollars(value["usd"], where)
    except StateError as error:
        return [str(error)]
    return []


def _paid_run_problems(
    record: dict[str, Any], entry: dict[str, Any], index: int
) -> list[str]:
    from adlc import execution

    if "authorization" in entry:
        return _legacy_paid_run_problems(record, entry, index)
    where = f"paid_runs[{index}]"
    required = {
        "id",
        "run",
        "item",
        "kind",
        "basis",
        "budget_at_start",
        "reserved",
        "started",
        "ended",
        "actual",
        "unknown",
    }
    required |= (
        {"harness", "model"}
        if entry.get("kind") == "instruction"
        else {"target"}
        if entry.get("kind") == "external"
        else {"account", "target"}
    )
    if set(entry) - {"evidence"} != required:
        return [f"{where} has incomplete or mixed paid-run fields"]
    if not isinstance(entry["id"], str) or not PAID_RUN_ID.fullmatch(entry["id"]):
        return [f"{where}.id must be P<n>"]
    found = _identity_problems(entry)
    if (
        not isinstance(entry["item"], str)
        or not ITEM_ID.fullmatch(entry["item"])
        or not isinstance(entry["basis"], str)
        or not entry["basis"].strip()
    ):
        found.append(f"{where} needs an item name and reservation basis")
    if type(entry["run"]) is not int or entry["run"] < 1:
        found.append(f"{where}.run must name a stage run")
    elif (row := _run_rows(record).get(entry["run"])) is not None and row.get(
        "stage"
    ) not in STAGES:
        found.append(f"{where}.run belongs to an ineligible stage")
    found += _new_meters_problems(entry["reserved"], f"{where}.reserved")
    found += execution._instant_problems(entry["started"], f"{where}.started")
    if entry["ended"] is None:
        if entry["actual"] is not None or entry["unknown"] != []:
            found.append(f"{where} has actual spend but no end")
    else:
        found += execution._instant_problems(entry["ended"], f"{where}.ended")
        found += _new_meters_problems(entry["actual"], f"{where}.actual")
        if isinstance(entry["ended"], str) and entry["ended"] < entry["started"]:
            found.append(f"{where} ends before it starts")
        unknown = entry["unknown"]
        if (
            not isinstance(unknown, list)
            or any(not isinstance(m, str) or m not in METERS for m in unknown)
            or len(set(unknown)) != len(unknown)
        ):
            found.append(f"{where}.unknown must list distinct meters")
    snapshot = entry["budget_at_start"]
    if not isinstance(snapshot, dict) or set(snapshot) != {
        "configured_usd",
        "increases",
        "accounted_usd",
    }:
        return [
            *found,
            f"{where}.budget_at_start needs configured_usd, increases, and accounted_usd",
        ]
    if any(
        not isinstance(snapshot[key], str)
        for key in ("configured_usd", "accounted_usd")
    ):
        return [*found, f"{where} captured dollars must be decimal strings"]
    grants = snapshot["increases"]
    if (
        not isinstance(grants, list)
        or any(not isinstance(d, str) for d in grants)
        or len(set(grants)) != len(grants)
    ):
        return [*found, f"{where} needs distinct increase decision IDs"]
    try:
        configured = _stored_dollars(snapshot["configured_usd"], where)
        accounted = _dollars(snapshot["accounted_usd"], where, bounded=False)
        increases = []
        for identifier in grants:
            decision = _decision(record, identifier)
            if "additional_usd" not in (_binding(decision) or {}) or binding_problems(
                record, decision
            ):
                return [*found, f"{where} names no valid increase {identifier}"]
            increases.append(
                _stored_dollars(decision["spending"]["additional_usd"], where)
            )
        if not found and _add(
            accounted, _stored_dollars(entry["reserved"]["usd"], where)
        ) > _add(configured, _sum(increases)):
            found.append(f"{where} reserves past its captured budget authority")
    except StateError as error:
        found.append(str(error))
    return found


def _run_line(entry: dict[str, Any]) -> str:
    identity = (
        f"{entry['harness']}, {entry['model']}"
        if entry.get("kind") == "instruction"
        else str(entry["target"])
        if entry.get("kind") == "external"
        else f"{entry['account']}, {entry['target']}"
    )
    return (
        f"{entry['id']} {entry['item']} ({identity}): accounted ${_text(_accounted(entry))}; "
        + (
            "open stop"
            if entry.get("ended") is None
            else f"actual {entry['actual']}; unknown {entry['unknown']}"
        )
    )


def status_lines(record: dict[str, Any]) -> list[str]:
    if record_problems(record):
        return ["  Feature spending budget: invalid spending metadata"]
    try:
        budget = totals(record)
    except StateError as error:
        return [f"  Feature spending budget unavailable: {error}"]
    return [
        "  Feature spending budget: "
        + "; ".join(f"{key} ${_text(value)}" for key, value in budget.items()),
        *(f"    {_run_line(entry)}" for entry in _paid_runs(record)),
    ]


def timeline_lines(record: dict[str, Any]) -> list[str]:
    """Historical evidence only; mutable operator configuration is not read."""
    if record_problems(record):
        return []
    lines = []
    for decision in record.get("decisions") or []:
        binding = _binding(decision)
        if binding is None:
            continue
        authority = (
            f"additional USD {binding['additional_usd']}"
            if "additional_usd" in binding
            else f"historical total {_shown(binding['total'])}"
        )
        lines.append(
            f"- {decision['id']} (stage run {binding['run']}): {authority}. {decision['question']} Answer: {decision['decision']}"
        )
    for entry in _paid_runs(record):
        lines.append(f"- {_run_line(entry)}.")
        if "budget_at_start" in entry:
            snapshot = entry["budget_at_start"]
            lines.append(
                f"  Start authority: configured USD {snapshot['configured_usd']}, increases {snapshot['increases']}, previously accounted USD {snapshot['accounted_usd']}."
            )
    return lines
