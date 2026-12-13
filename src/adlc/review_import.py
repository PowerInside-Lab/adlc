"""Import the facts of a captured Lead review without editing the report."""

from __future__ import annotations

import re
from typing import Any

from adlc import documents, events, state, workflow_rules

BLOCKING = {
    "spec-review": "reject",
    "plan-review": "reject",
    "code-review": "do not ship",
    "plan-security-review": "rework required",
    "code-security-review": "must-fix",
}
NEGATIVE = {*BLOCKING.values(), "do-not-ship"}
POSITIVE = {
    "spec-review": ("approve", "approve with changes"),
    "plan-review": ("approve", "approve with changes"),
    "code-review": ("ship", "ship with fixes"),
    "plan-security-review": ("security-approved",),
    "code-security-review": ("security-approved",),
}
HEADING = re.compile(
    r"^#{3,6}\s+[*_\x60]*([FSK]\d+)\b[*_\x60]*\s*(?:[—–:-]+\s*)?(.*)$", re.I
)
IDENTIFIER = re.compile(r"\b[FSK]\d+\b")


def verdict_of(text: str, stage: str) -> str:
    lines = documents._outside_fences(text)
    section = ""
    verdicts = []
    for line in lines:
        if line.startswith("## "):
            section = line[3:].strip().lower()
        if line.strip(" *_\x60.").lower() in NEGATIVE:
            return line.strip(" *_\x60.").lower()
        if section == "verdict" or re.match(r"^(?:#+\s*)?[* ]*verdict\b", line, re.I):
            line = re.sub(r"^(?:#+\s*)?[* ]*verdict\b[\s:*—–-]*", "", line, flags=re.I)
            value = documents.listed_value(line, (*NEGATIVE, *POSITIVE[stage]))
            if value:
                verdicts.append(value)
    return next((v for v in verdicts if v in NEGATIVE), next(iter(verdicts), ""))


def _field(block: str, key: str) -> str:
    match = re.search(rf"(?im)^[ \t*-]*{key}:[ \t*]*(.+?)\s*$", block)
    return match[1].rstrip(".") if match else ""


def _record(source: str, title: str, body: list[str]) -> dict[str, Any]:
    fields = documents._read_fields(body, 0)
    block = "\n".join(body).strip()
    for field, choices in documents._FIELD_VALUES.items():
        raw = _field(block, field)
        if raw and field not in fields:
            fields[field] = documents.listed_value(raw, choices) or raw
    kind = source[:1] or "F"
    severity = documents.listed_value(
        title, documents.SEVERITY_WORDS
    ) or documents.listed_value(_field(block, "Severity"), documents.SEVERITY_WORDS)
    if severity:
        title = re.sub(rf"^[*_\x60]*{severity}\b[\s*_\x60:—–-]*", "", title, flags=re.I)
    return {
        "source_id": source,
        "kind": kind,
        "title": title or block.split("\n")[0] or source,
        "severity": severity,
        "attacker": fields.get("attacker", ""),
        "impact": fields.get("impact", ""),
        "action": fields.get("action", ""),
        "risk": _field(block, "Risk"),
        "class": fields.get("class", ""),
        "prefilter": fields.get("pre-filter", ""),
        "scope": _field(block, "Scope"),
        "scope_revision": fields.get("scope revision", ""),
        "proposed": fields.get("proposed", "") or _field(block, "Proposed decision"),
        "evidence_runs": [
            int(n) for n in re.findall(r"(?i)\bVerification run:\s*(\d+)\b", block)
        ],
        "excerpt": (title + "\n" + block).strip()[:1024],
        **({"restates": ref} if (ref := _field(block, "Restates")) else {}),
    }


def _objections(lines: list[str], known: set[str]) -> list[str]:
    """Preserve top-level prose bullets outside numbered finding blocks."""
    reasons = []
    finding_level = 0
    for line in lines:
        heading = re.match(r"^(#{1,6})\s+", line)
        if heading:
            level = len(heading[1])
            if HEADING.match(line):
                finding_level = min(finding_level, level) if finding_level else level
            elif finding_level and level <= finding_level:
                finding_level = 0
            continue
        if finding_level:
            continue
        match = re.match(r"^[-*+]\s+(.+)", line)
        if not match:
            continue
        reason = match[1].strip()
        if reason.strip(" *_.").lower() in {"none", "n/a", "no findings", "nothing"}:
            continue
        if re.match(
            r"^(?:[* ]*)(?:severity|scope(?: revision)?|class|basis|evidence|attacker|"
            r"impact|action|risk|pre-filter|verification run|proposed decision|restates|"
            r"verified absent|file|location|remedy|trigger|recommendation):", reason, re.I,
        ):
            continue
        ref = IDENTIFIER.match(reason.lstrip("*_["))
        if not ref or ref[0] not in known:
            reasons.append(reason)
    return reasons


def finding_texts(text: str) -> list[tuple[dict[str, Any], str]]:
    """Each finding heading of a report as its record and its whole text.

    The record keeps only the first 1,024 characters as `excerpt`; the
    cross-feature extractor reads the paths of the whole finding.
    """
    lines = documents._outside_fences(text)
    found = []
    for index, line in enumerate(lines):
        match = HEADING.match(line)
        if not match:
            continue
        end = index + 1
        while end < len(lines) and not lines[end].startswith("#"):
            end += 1
        body = lines[index + 1 : end]
        found.append(
            (_record(match[1].upper(), match[2].strip(), body), "\n".join(body))
        )
    return found


def findings(text: str) -> list[dict[str, Any]]:
    return [record for record, _ in finding_texts(text)]


def _supplement(item: dict[str, Any], fields: dict[str, Any]) -> None:
    for key, value in fields.items():
        if (
            key
            not in {
                "scope",
                "scope_revision",
                "severity",
                "action",
                "risk",
                "attacker",
                "impact",
                "class",
                "evidence_runs",
            }
            or item[key]
        ):
            raise state.StateError(
                "A Lead supplement may only supply absent factual fields."
            )
        if key == "evidence_runs":
            if not isinstance(value, list) or not all(
                type(n) is int and n > 0 for n in value
            ):
                raise state.StateError("Evidence runs must be positive run numbers.")
        elif not isinstance(value, str) or not value.strip():
            raise state.StateError("A factual field needs a value.")
        allowed = {"severity": documents.SEVERITY_WORDS, **documents._FIELD_VALUES}
        choices = allowed.get(key.replace("_", " "))
        if choices and value not in choices:
            raise state.StateError(f"Use a listed {key} value.")
        item[key] = value


def readable(text: str) -> bool:
    """A verdict or a human-readable observation survives missing structure."""
    return any(
        re.search(r"[^\W\d_]{2,}", line) and not line.startswith("#")
        for line in documents._outside_fences(text)
    ) or any(
        HEADING.match(line) or re.match(r"^#+ Verdict:\s*\w", line, re.I)
        for line in documents._outside_fences(text)
    )


def concrete_drafts(text: str, request: str) -> list[dict[str, Any]]:
    return [
        {**item, "origin_request_id": request}
        for item in findings(text)
        if item["title"] != item["source_id"]
        and any(
            item.get(key)
            for key in ("severity", "action", "impact", "proposed", "evidence_runs")
        )
    ]


def prior_drafts(record: dict[str, Any], child: dict[str, Any]) -> list[dict[str, Any]]:
    drafts = []
    for attempt in (record.get("lead") or {}).get("children", []):
        if attempt["status"] == "failed" and all(
            attempt.get(k) == child.get(k) for k in ("stage", "run_seq", "phases")
        ):
            drafts.extend(attempt["failure"].get("drafts", []))
    return drafts


def _carry_drafts(
    record: dict[str, Any],
    child: dict[str, Any],
    visible: str,
    items: list[dict[str, Any]],
) -> None:
    for draft in prior_drafts(record, child):
        reference = draft["origin_request_id"] + "/" + draft["source_id"]
        if re.search(
            rf"(?im)^[-* ]*Verified absent: +{re.escape(reference)} +[—–-] +\S.+$",
            visible,
        ):
            continue
        # A restated title may change, but a reference cannot downgrade an action.
        linked = next((item for item in items if item.get("restates") == reference
                       and item["kind"] == draft["kind"]), None)
        if linked and all(
            not draft[k] or linked[k] == draft[k]
            for k in ("scope_revision", "scope", "severity", "action", "class", "attacker", "impact")
        ):
            linked["origin_request_id"] = draft["origin_request_id"]
            continue
        # Reusing a number alone does not address a concern.
        if not any(
            all(
                item[k] == draft[k]
                for k in (
                    "kind",
                    "title",
                    "scope_revision",
                    "scope",
                    "severity",
                    "action",
                    "class",
                    "attacker",
                    "impact",
                )
            )
            for item in items
        ):
            items.append(dict(draft))


def review_entry(
    ws: state.Workspace,
    child: dict[str, Any],
    result: dict[str, Any],
    text: str,
    supplement: dict[str, Any] | None = None,
) -> dict[str, Any]:
    stage = child["stage"]
    supplement = supplement or {}
    stated = verdict_of(text, stage)
    if not isinstance(supplement, dict) or any(
        not isinstance(value, dict)
        for key, value in supplement.items()
        if key != "verdict"
    ):
        raise state.StateError(
            "Use a JSON object with a verdict or fields by canonical finding ID."
        )
    if "verdict" in supplement and (
        stated or supplement["verdict"] not in (*POSITIVE[stage], *NEGATIVE)
    ):
        raise state.StateError("Only a missing verdict can be supplied for this stage.")
    verdict = stated or supplement.get("verdict", "")
    visible = "\n".join(documents._outside_fences(text))
    items = findings(visible)
    previous = documents.previous_findings(ws.state)
    origins = {
        f
        for e in ws.state.get("history", [])
        if e.get("review")
        for f in e.get("findings", [])
    }
    sections = {k.lower(): v for k, v in documents.review_sections(visible).items()}
    checks = sections.get("earlier finding checks", [])
    closures = []
    checked = set()
    for row in documents.review_table(checks, 7):
        identifier = row[0].strip("*_\x60 ")
        if identifier not in origins:
            continue
        checked.add(identifier)
        if (
            documents.listed_value(row[3], documents.CLOSURE_RESULTS)
            not in ("verified-fix", "retained-decision")
            or not row[4]
            or documents.listed_value(row[5], documents.BLOCKS_ANSWERS) != "no"
        ):
            closures.append(identifier)
    for line in checks:
        if "remaining-defect" in line.lower():
            closures.extend(i for i in IDENTIFIER.findall(line) if i in origins)
    # A skipped recheck carries an old finding forward, but the critic may
    # still have put the only new objections in the verdict.
    reported_closure = bool(closures)
    context = workflow_rules.review_context(ws.state, stage, tuple(child["phases"]))
    for earlier in context.previous:
        closures.extend(
            i for i in workflow_rules.unresolved_findings(earlier) if i not in checked
        )
    defects = _field(visible, "Defects")
    has_defects = bool(
        defects
        and not (
            documents.listed_value(defects, ("none", "no", "n/a"))
            or defects.strip(" *_.").lower() == "0"
        )
    )
    defined = {item["source_id"] for item in items}
    for ref in dict.fromkeys(IDENTIFIER.findall(defects)):
        if ref in defined:
            continue
        if ref in origins:
            closures.append(ref)
            reported_closure = True
        else:
            items.append(_record(ref, defects, []))
    closures = list(dict.fromkeys(closures))
    gap = documents.listed_value(_field(visible, "Meets the request"), ("partly", "no"))
    if not any(i["kind"] == "K" for i in items) and documents.listed_value(
        _field("\n".join(sections.get("simplicity result", [])), "Result"), ("fail",)
    ):
        items.append(
            {
                **_record(
                    "", "Failed simplicity assessment", sections["simplicity result"]
                ),
                "kind": "K",
            }
        )
    # Establish the objections before considering any Lead-supplied verdict.
    known = defined | set(closures)
    findings_lines = sections.get("findings", [])
    first_finding = next(
        (
            line.strip().lstrip("-*+ ").strip(" *_.").lower()
            for line in findings_lines
            if line.strip()
        ),
        "",
    )
    explicitly_clean_findings = (
        stated == POSITIVE[stage][0]
        and not gap
        and not has_defects
        and not items
        and not closures
        and first_finding
        in {"none", "n/a", "no findings", "no new findings", "nothing"}
    )
    reasons = (
        []
        if explicitly_clean_findings
        else _objections(findings_lines, known)
    )
    if not (defined or reported_closure) and (stated in NEGATIVE or not stated):
        reasons.extend(_objections(sections.get("verdict", []), known))
    for reason in dict.fromkeys(reasons):
        items.append(_record("", reason, [reason]))
    unclassified = "\n".join(findings_lines).strip(" .\n*_")
    if not items and not closures and (
        stated in NEGATIVE or gap or (not stated and unclassified.lower() not in {"", "none", "n/a", "no findings"})
        or (not stated and (not verdict or verdict in NEGATIVE))
        or has_defects
    ):
        items.append(_record("", visible.strip().split("\n")[0], [visible]))
    _carry_drafts(ws.state, child, visible, items)
    ids = []
    for item in items:
        kind = item["kind"]
        previous[kind] += 1
        identifier = f"{kind}{previous[kind]}"
        ids.append(identifier)
        item["id"] = identifier
        _supplement(item, supplement.get(identifier, {}))
        required = ["attacker", "impact", "action"] if kind == "S" else ["severity"]
        incomplete = [field for field in required if not item[field]]
        if item["class"] and item["class"] not in documents.STATED_CLASSES:
            incomplete.append("class")
        if item["scope_revision"] not in documents.SCOPE_REVISIONS:
            incomplete.append("scope_revision")
        if not item["source_id"]:
            incomplete.append("source_id")
        if kind == "S" and all(item[field] for field in required):
            try:
                expected = (
                    "track-with-trigger"
                    if item["prefilter"] == documents.DEPLOYMENT_STATE
                    else documents.classify(item["attacker"], item["impact"])
                )
                if expected != item["action"]:
                    incomplete.append("classification")
            except ValueError:
                incomplete.append("classification")
        item["incomplete_fields"] = incomplete
    if set(supplement) - {"verdict", *ids}:
        raise state.StateError("Use only the canonical IDs from collection.")
    incomplete = [i["id"] for i in items if i["incomplete_fields"]]
    if incomplete or not stated:
        events.warn(
            "report-readable",
            f"Check missing fields for {incomplete}."
            if incomplete
            else "The report omits a recognized verdict.",
            "Supply missing facts or resolve the preserved objections.",
        )
    simplicity = "fail" if any(i.startswith("K") for i in ids + closures) else "pass"
    blocking_closure = bool(closures)
    if closures and stage in {"code-security-review", "plan-security-review"}:
        originals = documents.review_findings(ws.root, ws.state, {"closure_findings": closures})
        blocking_closure = any(f.action == "act" for f in originals)
    if (
        verdict in NEGATIVE or not verdict or gap or blocking_closure or incomplete
        or any(i["action"] == "act" for i in items)
        or (stage in ("code-review", "plan-review", "spec-review") and any(
            i["severity"] == "Blocking" and i.get("origin_request_id") for i in items
        ))
    ):
        if not (stage == "code-security-review" and verdict == "do-not-ship"):
            verdict = BLOCKING[stage]
    elif items and verdict in ("approve", "ship"):
        verdict = POSITIVE[stage][1]
    entry = {
        "request_id": child["request_id"],
        "review": child["report"],
        "reviewed_sha": child["input_sha"],
        "reviewed_tree": result["reviewed_tree"],
        "original_report_digest": result["report_digest"],
        "verdict": verdict,
        "findings": ids,
        "finding_records": items,
        "closure_findings": closures,
        "simplicity": simplicity,
    }
    if "reviewed_tracked_tree" in result:
        entry["reviewed_tracked_tree"] = result["reviewed_tracked_tree"]
    if closures:
        entry["closure_scopes"] = {
            row[0]: row[6]
            for row in documents.review_table(checks, 7)
            if row[0] in closures
        }
    if stated != verdict:
        entry["critic_verdict"] = stated
    if supplement:
        entry["lead_supplement"] = {
            "by": ws.state["lead"]["owner"]["id"],
            "fields": supplement,
        }
    return entry
