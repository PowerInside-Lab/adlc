"""The lifecycle flow and its workflow: which stage follows, where the
lifecycle waits for the operator, and what it asks.

`references/stops.yml` is the one owner of those rules, and this module is how
every reader reaches it. `workflow_rules.derive_next_stage` reads the flow as it
applies to one record; `./adlc` asks `completion_hold` at every completion; the
resolve-pass validator calls `asks` on every finding. The skill's prose points
at the same file and restates nothing, so one edit moves the instruction and the
enforcement together, and no second successor table can disagree with the first.

A workflow is one entry of `route` and one entry of `stops`. A route entry
states the stages that follow the specification; a stops entry states the
direction check, the confirmation, the trial, the objects the operator
approves, and which finding decisions and question classes reach the operator.
An entry is a named set of values and has no behaviour of its own, so renaming
an entry with equal values changes no decision. `for_record` is the one writer
of a record's stage list: the specification, the route entry's stages, the
security critics the risk class adds, and the trial the stops entry adds.

A stop exists to put one decision in front of the operator. A rule stated only
in prose is read past in both directions: an agent stops where nothing is
decided, which costs the operator a return trip and stalls the feature until
they come back, and continues through a stop that was meant to hold. A file the
completion reads holds exactly the listed stops and nothing else; the
measurement that motivated it is in the recorded decision log.

A missing or malformed file is a refusal, never a default. Both silent defaults
are wrong in a different direction: holding nothing would carry a feature past
the operator's own approval, and holding everything would restore the load
this exists to remove. Neither failure announces itself, so the command stops
and names the file instead.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from adlc import documents, lifecycle, resources, workspace
from adlc.state import StateError

#: Bundled resource name for the workflow and stop rules.
STOPS_PATH = "references/stops.yml"
#: The top-level keys the file states, each required.
_TOP_KEYS: tuple[str, ...] = (
    "flow",
    "objects",
    "security_critics",
    "route",
    "stops",
    "structural_triggers",
)
#: The keys every route entry states.
_ROUTE_KEYS: tuple[str, ...] = ("stages",)
#: The keys every stops entry states.
_STOPS_KEYS: tuple[str, ...] = (
    "direction_check",
    "confirmation",
    "trial",
    "approvals",
    "finding_decisions",
    "questions",
)
#: The stops-entry switches, each a boolean.
_SWITCHES: tuple[str, ...] = ("direction_check", "confirmation", "trial")
#: The keys a feature's `stops` override may state. The read points exist only
#: here: they name a boundary with nothing to approve, which is one feature's
#: preference, never an entry's.
_HOLD_KEYS: tuple[str, ...] = ("hold_after", "hold_before")
_FINDING_DECISION_KEYS: tuple[str, ...] = (
    "ask_severity",
    "ask_classes",
    "ask_on_defer_or_reject_from",
)
#: The approval of the delivery: closing a feature does not by itself
#: authorise a merge, so an entry that approves it names it.
MERGE = "merge"
#: The question class every entry asks: a security question is the user's by
#: the `security-classification` rule, which a workflow preference cannot relax.
SECURITY = "security"
#: The entries `""` reads as: a record exists before its specification
#: completes and its workflow is calculated, and a default that fails toward
#: more process cannot carry a feature past a review or a stop it needed.
FULLEST_ROUTE = "all-reviews"
FULLEST_STOPS = "every-stop"
#: The route entry high risk selects. Below high risk it is refused: the
#: risk class is what adds the security reviews, so a lower class with this
#: entry would claim reviews the record never runs.
SECURED = "secured"
ROUTE_ALIASES = {
    "document": "doc-only",
    "phased": "plan",
    "planned": "plan-reviewed",
    "reviewed": "all-reviews",
    SECURED: "all-reviews",
}
#: The stage the record always runs first: every route entry follows it.
SPECIFICATION = "specification"
#: The stage the trial adds, and the stage it needs: a trial tries code.
ACCEPT = "accept"
IMPLEMENT = "implement"
#: The two effects an amendment declares; an entry that does not state
#: `wording` is a behaviour change, so a missing judgment removes no critic.
WORDING = "wording"
BEHAVIOUR = "behaviour"

#: Finding severities, weakest first. The order is the comparison: a threshold
#: selects itself and everything above it. `Blocking` is the review template's
#: own top severity, so it is here rather than folded into `High`.
SEVERITIES: tuple[str, ...] = ("Low", "Medium", "High", "Blocking")


@dataclass(frozen=True)
class FindingDecisions:
    """When the decision for a finding is the operator's rather than the agent's."""

    ask_severity: tuple[str, ...] = ()
    ask_classes: tuple[str, ...] = ()
    ask_on_defer_or_reject_from: str = ""

    def asks(self, *, severity: str, klass: str, decision: str) -> bool:
        """Whether this finding stops for the operator.

        Three independent reasons, because they protect different things: a
        severe finding is too costly to get wrong, a product or structural one
        is not the agent's to decide at all, and dropping a finding is a
        different act from fixing it — the agent may apply a proposed fix, but
        deciding that something will not be fixed belongs to the operator.
        """
        if severity in self.ask_severity:
            return True
        if klass in self.ask_classes:
            return True
        return is_deferred_or_rejected(decision) and _at_least(
            severity, self.ask_on_defer_or_reject_from
        )


def is_deferred_or_rejected(decision: str) -> bool:
    """Whether a finding decision drops the finding instead of fixing it.

    One predicate, because the workflow and the rejected-finding rate must
    agree on what "rejected" means: a rate that counted a word the workflow did
    not reserve would report a share of decisions nobody was ever asked to
    confirm.
    """
    lowered = decision.strip().lower()
    return lowered.startswith("defer") or lowered.startswith("reject")


@dataclass(frozen=True)
class Flow:
    """The stage order and the objects the stages write and criticise.

    An object is what the operator approves: its author stage writes it, and
    its critics review it in order. A security critic applies at high risk
    only, and there it is added by the risk class, never by a workflow entry.
    """

    stages: tuple[str, ...]
    authors: dict[str, str]
    critics: dict[str, tuple[str, ...]]
    security_critics: frozenset[str]
    acceptance: dict[str, str] = field(default_factory=dict)

    def object_of(self, stage: str) -> str:
        """The object `stage` authors, criticises, or accepts, or "" for none."""
        for name, author in self.authors.items():
            if (
                stage == author
                or stage in self.critics[name]
                or stage == self.acceptance.get(name)
            ):
                return name
        return ""


@dataclass(frozen=True)
class Workflow:
    """One route entry and one stops entry, with the feature's override applied.

    `stages` are the route entry's stages, which follow the specification;
    `for_record` derives the record's whole list from them.
    """

    route: str
    stops: str
    stages: tuple[str, ...] = ()
    direction_check: bool = False
    confirmation: bool = False
    trial: bool = False
    approvals: tuple[str, ...] = ()
    hold_after: tuple[str, ...] = ()
    hold_before: tuple[str, ...] = ()
    finding_decisions: FindingDecisions = field(default_factory=FindingDecisions)
    ask_question_classes: tuple[str, ...] = ()
    structural_triggers: tuple[str, ...] = ()

    def read_point(self, *, completed: str, successor: str) -> bool:
        """Whether the feature asked to stop here with nothing to approve."""
        return completed in self.hold_after or successor in self.hold_before


@dataclass(frozen=True)
class RecordFlow:
    """The flow as it applies to one record: the specification, its route
    entry's stages, the security critics its risk adds, and the trial its
    stops entry adds."""

    flow: Flow
    workflow: Workflow
    stages: tuple[str, ...]

    def applies(self, stage: str) -> bool:
        return stage in self.stages

    def successor(self, stage: str) -> str:
        """The next stage this record runs after `stage`, or ""."""
        if stage not in self.flow.stages:
            return ""
        for following in self.flow.stages[self.flow.stages.index(stage) + 1 :]:
            if following in self.stages:
                return following
        return ""

    def object_critics(self, name: str) -> tuple[str, ...]:
        """The critics of one object this record runs, in order."""
        return tuple(c for c in self.flow.critics.get(name, ()) if c in self.stages)

    def first_stage(self) -> str:
        return self.stages[0] if self.stages else ""


def _at_least(severity: str, threshold: str) -> bool:
    """Whether `severity` is at or above `threshold` in the shared order.

    An unknown severity on either side answers False rather than raising: the
    caller is deciding whether to stop, and a word this module does not know is
    not evidence that it must. An empty threshold is how an entry says that
    dropping a finding needs no confirmation of its own.
    """
    if severity not in SEVERITIES or threshold not in SEVERITIES:
        return False
    return SEVERITIES.index(severity) >= SEVERITIES.index(threshold)


def stops_path() -> str:
    """Display name for the bundled stop rules resource."""
    return STOPS_PATH


@lru_cache(maxsize=8)
def _parse_stops(text: str) -> Any:
    """The parsed stop file, once per distinct text.

    The key is the text and not the path: a test rewrites one path with several
    bodies, and a text key stays exact without an invalidation rule. The map is
    shared between callers, and no reader in this module mutates it.
    """
    return workspace.parse_yaml(text)


def _document() -> dict[str, Any]:
    path = stops_path()
    try:
        parsed = _parse_stops(resources.read_reference("stops.yml"))
    except FileNotFoundError:
        raise StateError(
            f"the stop file {STOPS_PATH} is missing, so no completion can "
            "say whether it waits for the operator",
            f"restore {path} from the skill, or `git checkout` it",
        ) from None
    except yaml.YAMLError as error:
        raise StateError(
            f"the stop file {STOPS_PATH} is not readable YAML: {error}",
            f"repair {path}",
        ) from None
    if not isinstance(parsed, dict):
        raise StateError(
            f"the stop file {STOPS_PATH} is not a map of {_TOP_KEYS}",
            f"repair {path}",
        )
    problems = [f"{key} is missing" for key in _TOP_KEYS if key not in parsed]
    problems += [f"key {key!r} is unknown" for key in parsed if key not in _TOP_KEYS]
    if problems:
        raise StateError(
            f"the stop file {STOPS_PATH} is malformed: " + "; ".join(problems),
            f"repair {path}",
        )
    return parsed


def flow() -> Flow:
    """The one stage order and object map every reader of the flow uses."""
    parsed = _document()
    stages = parsed["flow"]
    objects = parsed["objects"]
    security = parsed["security_critics"]
    known = timeline_stage_ids()
    problems: list[str] = []
    if not _is_str_list(stages):
        problems.append("flow must be a list of stage ids")
        stages = []
    problems += [f"flow {s!r} is not a stage id" for s in stages if s not in known]
    if not isinstance(objects, dict):
        problems.append("objects must be a map of object names")
        objects = {}
    authors: dict[str, str] = {}
    critics: dict[str, tuple[str, ...]] = {}
    acceptance: dict[str, str] = {}
    for name, body in objects.items():
        if not isinstance(body, dict) or not isinstance(body.get("author"), str):
            problems.append(f"objects.{name} must state an author stage")
            continue
        if not _is_str_list(body.get("critics")):
            problems.append(f"objects.{name}.critics must be a list of stage ids")
            continue
        authors[str(name)] = body["author"]
        critics[str(name)] = tuple(body["critics"])
        accepted = body.get("acceptance")
        if accepted is not None and not isinstance(accepted, str):
            problems.append(f"objects.{name}.acceptance must be one stage id")
            accepted = None
        if accepted:
            acceptance[str(name)] = accepted
        for stage in (
            body["author"],
            *body["critics"],
            *([accepted] if accepted else []),
        ):
            if stage not in stages:
                problems.append(f"objects.{name} names {stage!r}, which is not in flow")
    if not _is_str_list(security):
        problems.append("security_critics must be a list of stage ids")
        security = []
    reviewed = {c for chain in critics.values() for c in chain}
    problems += [
        f"security_critics {s!r} is not a critic of any object"
        for s in security
        if s not in reviewed
    ]
    if problems:
        raise StateError(
            f"the flow in {STOPS_PATH} is malformed: " + "; ".join(problems),
            f"repair {stops_path()}",
        )
    return Flow(
        stages=tuple(stages),
        authors=authors,
        critics=critics,
        security_critics=frozenset(security),
        acceptance=acceptance,
    )


def names(part: str) -> tuple[str, ...]:
    """The entry names the shipped file states for `part`: route or stops."""
    entries = _document()[part]
    return tuple(entries) if isinstance(entries, dict) else ()


def normalize_route(route: str) -> str:
    """Interpret saved route names without rewriting their records."""
    return ROUTE_ALIASES.get(route, route)


def route_value(chosen: dict[str, Any]) -> str:
    """Read either route key and refuse conflicting saved choices."""
    if "route" in chosen and "reviews" in chosen:
        if normalize_route(chosen["route"]) != normalize_route(chosen["reviews"]):
            raise StateError(
                "workflow.route and workflow.reviews conflict",
                "select the intended route before saving the record",
            )
    if SECURED in (chosen.get("route"), chosen.get("reviews")):
        return SECURED
    return str(chosen.get("route", chosen.get("reviews")) or "")


def canonical_workflow(state: dict[str, Any]) -> dict[str, str]:
    """Prepare a workflow write, retaining legacy finding decisions."""
    chosen = state.get("workflow") or {}
    route = route_value(chosen)
    if route == SECURED and state.get("risk") in (None, "", "unclassified"):
        return {"route": route, "stops": str(chosen.get("stops") or "")}
    if route == SECURED:
        policy = effective(state).finding_decisions
        canonical = load(
            normalize_route(route), str(chosen.get("stops") or FULLEST_STOPS)
        )
        if policy.ask_severity != canonical.finding_decisions.ask_severity:
            override = state.setdefault("stops", {}).setdefault("finding_decisions", {})
            override["ask_severity"] = list(policy.ask_severity)
    return {"route": normalize_route(route), "stops": str(chosen.get("stops") or "")}


def load(route: str, stops: str) -> Workflow:
    """The shipped entries `route` and `stops`, with no feature override."""
    parsed = _document()
    lifecycle_flow = flow()
    triggers = parsed.get("structural_triggers")
    if not _is_str_list(triggers):
        raise StateError(
            f"the stop file {STOPS_PATH} is malformed: structural_triggers must be "
            "a list of strings",
            f"repair {stops_path()}",
        )
    review_body = _entry(parsed, "route", normalize_route(route))
    stops_body = _entry(parsed, "stops", stops)
    problems = [
        *(f"route.{route}: {p}" for p in route_problems(review_body, lifecycle_flow)),
        *(
            f"stops.{stops}: {p}"
            for p in stops_entry_problems(stops_body, lifecycle_flow)
        ),
    ]
    if problems:
        raise StateError(
            f"the workflow in {STOPS_PATH} is malformed: " + "; ".join(problems),
            f"repair {stops_path()}",
        )
    finding_decisions = stops_body["finding_decisions"]
    severities = tuple(finding_decisions["ask_severity"])
    if severities and route == SECURED and "Medium" not in severities:
        severities += ("Medium",)
    return Workflow(
        route=normalize_route(route),
        stops=stops,
        stages=tuple(review_body["stages"]),
        direction_check=stops_body["direction_check"],
        confirmation=stops_body["confirmation"],
        trial=stops_body["trial"],
        approvals=tuple(stops_body["approvals"]),
        finding_decisions=FindingDecisions(
            ask_severity=severities,
            ask_classes=tuple(finding_decisions["ask_classes"]),
            ask_on_defer_or_reject_from=str(
                finding_decisions["ask_on_defer_or_reject_from"] or ""
            ),
        ),
        ask_question_classes=tuple(stops_body["questions"]["ask_classes"]),
        structural_triggers=tuple(triggers),
    )


def _entry(parsed: dict[str, Any], part: str, name: str) -> Any:
    entries = parsed[part]
    if not isinstance(entries, dict) or name not in entries:
        raise StateError(
            f"the stop file {STOPS_PATH} states no {part} entry {name!r}; it states "
            f"{sorted(entries) if isinstance(entries, dict) else []}",
            f"name one of those entries with `./adlc workflow <slug> --{part} "
            f"<entry>`, or add {name} to {stops_path()}",
        )
    return entries[name]


def selected(state: dict[str, Any]) -> tuple[str, str]:
    """The record's route and stops entries; `""` reads as the fullest."""
    chosen = state.get("workflow")
    chosen = chosen if isinstance(chosen, dict) else {}
    return (
        route_value(chosen) or FULLEST_ROUTE,
        str(chosen.get("stops") or FULLEST_STOPS),
    )


def effective(
    state: dict[str, Any],
    *,
    root: Path | None = None,
    destination: str = "",
    source: str | None = None,
) -> Workflow:
    """The workflow this feature runs under: the shipped entries, plus its override.

    The override is merged key by key, so a feature that changes one rule keeps
    every other rule the shipped file states — and keeps gaining later changes
    to them.
    """
    base = load(*selected(state))
    override = state.get("stops")
    if override and not isinstance(override, dict):
        raise StateError(
            "the workspace `stops` override is not a map of stop keys",
            "remove the key with a hand edit and run `./adlc validate`",
        )
    result = _merged(base, override) if override else base
    if root is not None:
        from adlc import config

        if not destination:
            try:
                destination = workspace.selected_branch_name(root, state)
            except ValueError:
                destination = ""
        protected = config.load_config(root).protected_branches
        needs_merge = (
            destination in protected
            or (state.get("branch") if source is None else source) in protected
            or (
                state.get("risk") == "high"
                and MERGE not in result.approvals
                and part_source(state, "stops") != "operator"
                and not high_risk_unattended_merge(
                    root, state, destination=destination, source=source
                )
            )
        )
        if needs_merge:
            result = replace(
                result, approvals=tuple(dict.fromkeys((*result.approvals, MERGE)))
            )
    return result


def for_record(state: dict[str, Any]) -> RecordFlow:
    """The flow one record runs, from its one writer of the stage list.

    The order is fixed: the specification, always first; the route entry's
    stages; each security critic once, at high risk, when its object's author
    stage is in that list; and the trial, only when the stops entry has it and
    the list includes `implement`. No entry names a security critic or the
    trial, so no stage is added twice and the specification is always first.
    """
    lifecycle_flow = flow()
    workflow = effective(state)
    high = state.get("risk") == "high"
    chosen = {SPECIFICATION, *workflow.stages}
    if workflow.trial and IMPLEMENT in chosen:
        chosen.add(ACCEPT)
    stages: list[str] = []
    for stage in lifecycle_flow.stages:
        if stage in lifecycle_flow.security_critics:
            author = lifecycle_flow.authors[lifecycle_flow.object_of(stage)]
            if high and author in chosen:
                stages.append(stage)
        elif stage in chosen:
            stages.append(stage)
    return RecordFlow(flow=lifecycle_flow, workflow=workflow, stages=tuple(stages))


def workflow_problems(state: dict[str, Any]) -> list[str]:
    """Every way a record's `workflow` key is malformed; [] when valid.

    Two string values, each an entry the shipped file states or `""`; and
    `secured` stays pending before classification and requires high risk once
    classified, because risk adds its security reviews. Completed features retain the workflow that
    records their finished execution.
    """
    chosen = state.get("workflow")
    if not isinstance(chosen, dict):
        return ["workflow must be a map with the keys route and stops"]
    problems = [
        f"workflow key {key!r} is unsupported"
        for key in sorted(set(chosen) - {"route", "reviews", "stops"})
    ]
    for part in ("route", "reviews", "stops"):
        if part in ("route", "reviews") and part not in chosen:
            continue
        value = chosen.get(part)
        if not isinstance(value, str):
            problems.append(f'workflow.{part} must be an entry name or ""')
        elif value and (
            normalize_route(value) if part != "stops" else value
        ) not in names("stops" if part == "stops" else "route"):
            problems.append(f"workflow.{part} {value!r} is not a supported entry")
    if "route" not in chosen and "reviews" not in chosen:
        problems.append('workflow.route must be an entry name or ""')
    if not problems:
        try:
            raw_route = route_value(chosen)
        except StateError as error:
            problems.append(str(error))
        else:
            if raw_route == SECURED and state.get("risk") in ("low", "medium"):
                problems.append(secured_refusal(state.get("risk")))
    return problems


def secured_refusal(risk: Any) -> str:
    """Why classified low or medium risk refuses `secured`, naming its correction."""
    return (
        f"workflow.route {SECURED!r} needs risk high, and the risk is {risk!r}: "
        "the risk class adds the security reviews; correct the class with "
        "`./adlc risk <slug> high`"
    )


# --- the calculation (references/workflow.md) -----------------------------------------


@dataclass(frozen=True)
class Facts:
    """The route answers, risk, and supported judgments; stops need no answers
    before the specification."""

    risk: str = "unclassified"
    product_rule: bool = False
    design_decision: bool = False
    document: bool = False
    bookkeeping: bool = False
    exact_request: bool = False


def _yes_no(answer: bool) -> str:
    return "yes" if answer else "no"


def calculate_route(facts: Facts) -> tuple[str, str]:
    """The route entry and the row that gave it: the first row that matches."""
    if facts.document:
        return "doc-only", "row 1: the deliverable is the specification itself"
    if facts.bookkeeping:
        return "direct", "row 2: the change is bookkeeping only"
    answers = (
        f"rule of the product {_yes_no(facts.product_rule)}; "
        f"design decision {_yes_no(facts.design_decision)}"
    )
    if facts.risk != "high":
        return (
            "plan" if facts.design_decision else "direct",
            f"row 3: {answers}; risk below high",
        )
    if not facts.product_rule:
        return (
            "plan-reviewed" if facts.design_decision else "direct",
            f"row 4: {answers}; risk high",
        )
    if not facts.design_decision:
        return "spec-reviewed", f"row 5: {answers}"
    return "all-reviews", f"row 6: {answers}; risk high"


#: The section that holds the two route answers.
ROUTE_SECTION = "### Route answers"
#: The two route questions: the key each answer is saved under, and the words
#: its line starts with (`references/specification.md`, step 4).
ROUTE_QUESTIONS: tuple[tuple[str, str], ...] = (
    ("product_rule", "Changes a rule of the product"),
    ("design_decision", "Contains a design decision"),
)


def route_answers(text: str) -> dict[str, dict[str, Any]]:
    """Read the two answer lines of the one `### Route answers` section.

    Each answer is `{"answer": False}` or `{"answer": True, "named": <thing>}`.
    Fenced lines and quoted lines are examples, not answers. A missing or
    repeated section or line, a line outside the section, a value other than
    yes or no, and a yes that names nothing refuse the completion before
    anything is saved, because a guessed answer would select a route that the
    author never stated.
    """
    lines = documents._outside_fences(text)
    sections = [
        i
        for i, line in enumerate(lines)
        if re.match(r"^#{2,4}\s+route\s+answers\s*$", line, re.IGNORECASE)
    ]
    problem = ""
    answers: dict[str, dict[str, Any]] = {}
    if len(sections) != 1:
        problem = f"it has {len(sections)} `{ROUTE_SECTION}` sections, not one"
    else:
        start = sections[0]
        level = len(lines[start].lstrip().split()[0])
        end = next(
            (
                i
                for i in range(start + 1, len(lines))
                if re.match(rf"^#{{1,{level}}}\s", lines[i])
            ),
            len(lines),
        )
        for key, words in ROUTE_QUESTIONS:
            found = [
                i
                for i, line in enumerate(lines)
                if re.match(
                    rf"^\s*(?:[-*+]|\d+[.)])?\s*[*`_]*{re.escape(words)}\b",
                    line,
                    re.IGNORECASE,
                )
            ]
            if len(found) != 1:
                problem = f"it has {len(found)} lines {words!r}, not one"
                break
            if not start < found[0] < end:
                problem = f"the line {words!r} is outside the section"
                break
            cleaned = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", lines[found[0]].strip())
            cleaned = cleaned.replace("**", "").strip()
            if cleaned.endswith("."):
                cleaned = cleaned[:-1].rstrip()
            match = re.fullmatch(
                rf"{re.escape(words)}\s*:\s*(?:(no)|yes\s*(?:--|[—–-])\s*(.*\S))",
                cleaned,
                re.IGNORECASE,
            )
            if match is None:
                problem = (
                    f"the line {words!r} is not `no`, or `yes` with the thing it names"
                )
                break
            answers[key] = (
                {"answer": False}
                if match[1]
                else {"answer": True, "named": match[2].strip()}
            )
    if problem:
        raise StateError(
            f"the specification needs exactly one `{ROUTE_SECTION}` section with "
            f"one line for each route question, outside code fences: {problem}",
            "write the section with the two lines "
            "**Changes a rule of the product: no.** or **Changes a rule of the "
            "product: yes — <the rule it changes>.**, and **Contains a design "
            "decision: no.** or **Contains a design decision: yes — <the design "
            "decision>.**; a yes names its thing (`references/specification.md`, "
            "step 4); then repeat completion",
        )
    return answers


def done_when_items(text: str) -> int:
    """Count the list items of the one `## Done when` section, excluding fences.

    The acceptance worker tries each item and has no other list, so a
    specification without an item would leave it nothing to try.
    """
    lines = documents._outside_fences(text)
    sections = [
        i
        for i, line in enumerate(lines)
        if re.match(r"^#{2,3}\s+done\s+when\s*$", line, re.IGNORECASE)
    ]
    if len(sections) != 1:
        return 0
    level = len(lines[sections[0]].lstrip().split()[0])
    end = next(
        (
            i
            for i in range(sections[0] + 1, len(lines))
            if re.match(rf"^#{{1,{level}}}\s", lines[i])
        ),
        len(lines),
    )
    return sum(
        1
        for line in lines[sections[0] + 1 : end]
        if re.match(r"^(?:[-*+]|\d+[.)])\s+\S", line)
    )


def latest_calculation(state: dict[str, Any]) -> dict[str, Any] | None:
    """The latest specification's saved route answers, or None.

    The latest specification owns the scope, so an older scope's answers are
    never borrowed. An object saved before the route answers existed holds
    none and reads as absent: no reader uses its other facts.
    """
    for entry in reversed(state.get("history") or []):
        if entry.get("stage") == "specification":
            calculation = entry.get("workflow_calculation")
            if isinstance(calculation, dict) and "design_decision" in calculation:
                return calculation
            return None
    return None


#: The question under which a later stage records the answer yes to question 2
#: (`./adlc design-decision`).
DESIGN_DECISION_QUESTION = "route answer: design decision"
#: How that decision states its answer: `yes — <the named design decision>`.
DESIGN_DECISION_ANSWER = "yes — "


def effective_answers(state: dict[str, Any]) -> dict[str, Any] | None:
    """The latest specification's saved answers, with a later answer applied.

    A plan or implement worker that finds a design decision records it as a
    decision; the latest one made after the latest specification finished
    sets question 2 to yes, with its named thing, its stage, and its decision
    id. A re-specification states its own answers, so an earlier statement
    does not apply to it. Returns None when the specification saved no answers.
    """
    calculation = latest_calculation(state)
    if calculation is None:
        return None
    finished = next(
        str(entry.get("finished") or "")
        for entry in reversed(state.get("history") or [])
        if entry.get("stage") == SPECIFICATION
    )
    later = [
        decision
        for decision in state.get("decisions") or []
        if isinstance(decision, dict)
        and decision.get("question") == DESIGN_DECISION_QUESTION
        and str(decision.get("at") or "") >= finished
    ]
    if not later:
        return calculation
    decision = later[-1]
    return {
        **calculation,
        "design_decision": {
            "answer": True,
            "named": str(decision.get("decision") or "").removeprefix(
                DESIGN_DECISION_ANSWER
            ),
            "stage": str(decision.get("stage") or ""),
            "decision": str(decision.get("id") or ""),
        },
    }


def calculation_facts(calculation: dict[str, Any], risk: str) -> Facts:
    return Facts(
        risk=risk,
        product_rule=calculation["product_rule"]["answer"],
        design_decision=calculation["design_decision"]["answer"],
        document=calculation.get("document", False),
        bookkeeping=calculation.get("bookkeeping", False),
        exact_request=calculation.get("exact_request", False),
    )


def route_facts_available(calculation: dict[str, Any] | None) -> bool:
    """Only observed judgments can justify recalculating a saved route."""
    return calculation is not None and (
        calculation.get("document") is True
        or ("document" in calculation and "bookkeeping" in calculation)
    )


def part_source(state: dict[str, Any], part: str) -> str:
    """Read selection authority from existing workflow decisions."""
    for decision in reversed(state.get("decisions") or []):
        if decision.get("question") != "workflow":
            continue
        text = str(decision.get("decision") or "")
        aliases = ("route", "reviews") if part == "route" else (part,)
        if not any(
            clause.strip().startswith(alias + " ")
            for clause in text.split(";")
            for alias in aliases
        ):
            continue
        if decision.get("decided_by") == "user":
            return "operator"
        source = f"repository workflow.{part}"
        return source if source in text else "calculation"
    return "saved record"


def fixed_parts(state: dict[str, Any]) -> frozenset[str]:
    return explicit_parts(state) | frozenset(
        part
        for part in ("route", "stops")
        if part_source(state, part).startswith("repository ")
    )


def high_risk_unattended_merge(
    root: Path,
    state: dict[str, Any],
    *,
    destination: str = "",
    source: str | None = None,
) -> bool:
    """Whether high-risk features may merge unattended on this feature's target.

    Unattended high-risk delivery applies only when the repository enables
    `workflow.unattended_merge` and the feature targets a non-protected branch
    other than the repository's remote default branch (`origin/HEAD`). If
    either branch cannot be resolved, fail closed and keep merge approval.
    """
    from adlc import config

    loaded = config.load_config(root)
    if not loaded.workflow.unattended_merge:
        return False
    default_head = workspace.default_branch_head(root)
    if not default_head:
        return False
    default_branch = default_head[0]
    if not destination:
        try:
            destination = workspace.selected_branch_name(root, state)
        except ValueError:
            return False
    if destination == default_branch:
        return False
    protected = loaded.protected_branches
    branch = str((state.get("branch") if source is None else source) or "")
    return destination not in protected and branch not in protected


def high_risk_stops(
    entry: str, risk: str, *, allow_unattended: bool = False
) -> str:
    """Add the required merge obligation to non-user stops at high risk."""
    return (
        {"no-stops": "end-only", "start-only": "start-and-end"}.get(entry, entry)
        if risk == "high" and not allow_unattended
        else entry
    )


def _answer_text(answer: dict[str, Any]) -> str:
    if not answer["answer"]:
        return "no"
    if answer.get("decision"):
        return (
            f"yes ({answer['named']}), changed at {answer['stage']} by "
            f"{answer['decision']}"
        )
    return f"yes ({answer['named']})"


def route_stages(entry: str) -> tuple[str, ...]:
    """The stages one shipped route entry states."""
    return tuple(_entry(_document(), "route", normalize_route(entry))["stages"])


def calculation_lines(state: dict[str, Any]) -> list[str]:
    """Explain the saved answers, with a later answer applied, without asking
    models or changing the effective route."""
    calculation = effective_answers(state)
    sources = "; ".join(
        f"{part}: {part_source(state, part)}" for part in ("route", "stops")
    )
    if not route_facts_available(calculation):
        return [
            f"Route calculation: judgments unavailable; selected route retained; {sources}."
        ]
    selected = normalize_route(route_value(state.get("workflow") or {})) or "unset"
    original, row = calculate_route(calculation_facts(calculation, calculation["risk"]))
    line = (
        "Route calculation: rule of the product "
        f"{_answer_text(calculation['product_rule'])}; design decision "
        f"{_answer_text(calculation['design_decision'])}; original risk "
        f"{calculation['risk']}; {row}; route {original}: "
        f"{', '.join(route_stages(original))}"
    )
    risk = str(state.get("risk") or "unclassified")
    if risk != calculation["risk"]:
        current, current_row = calculate_route(calculation_facts(calculation, risk))
        line += (
            f"; current risk {risk}: {current_row}, route {current}: "
            f"{', '.join(route_stages(current))}"
        )
    line += f"; selected route {selected}"
    if "route" in explicit_parts(state):
        line += "; operator choice is effective"
    return [f"{line}; {sources}"]


def calculate_stops(
    facts: Facts,
    *,
    unattended_merge: bool = False,
    high_risk_unattended: bool = False,
) -> tuple[str, str]:
    """The stops entry and the row that gave it: the first row that matches.

    Bookkeeping below high risk uses `no-stops`.
    With unattended merge, exact requests use `no-stops` and other requests use
    `start-only` below high risk, and also at high risk when
    `high_risk_unattended` permits unattended delivery to a non-default,
    non-protected branch.
    Otherwise, exact requests use `end-only` and other requests use
    `start-and-end`, retaining the high-risk merge answer.
    Security reviews have their own owners (`calculate_route`, `for_record`).
    """
    if facts.bookkeeping and facts.risk != "high":
        return "no-stops", "row 1: the change is bookkeeping only"
    allow_unattended = unattended_merge and (
        facts.risk != "high" or high_risk_unattended
    )
    if facts.exact_request:
        return (
            "no-stops" if allow_unattended else "end-only",
            "row 2: specified behavior and check, with settled operator actions",
        )
    return (
        "start-only" if allow_unattended else "start-and-end"
    ), "row 3: every other feature"


def stronger_stops(first: str, second: str) -> str:
    """Combine automatic start and end obligations without discarding either."""
    if first == second or second == "no-stops":
        return first
    if first == "no-stops":
        return second
    if "every-stop" in (first, second):
        return "every-stop"
    return "start-and-end"


def completion_hold(state: dict[str, Any], *, completed: str, successor: str) -> str:
    """What a completion waits for: an approval, a read point, or nothing ("").

    An object's approval opens when the completion ends that object: the next
    stage belongs to another object, or to none. A `resolve` successor still
    belongs to the object whose findings it decides. It opens for the
    specification, and for another object only when a critic of this record
    reviewed it: a confirmation that opens at the specification's completion
    approves the specification itself and is reached before this, and a plan
    without a review has nothing for the operator to approve that the
    direction check did not already show. The code object is never an
    approval: the accepted trial is its approval. A `specification` successor
    follows only a `respecify` pass, which discards the object instead of
    ending it, so nothing remains to approve. A read point is the feature's
    own boundary with nothing to approve.
    """
    if state.get("status") == "closed":
        return ""
    record = for_record(state)
    ended = record.flow.object_of(str(state.get("stage") or ""))
    continuing = (
        ended
        if successor in ("resolve", SPECIFICATION)
        else record.flow.object_of(successor)
    )
    if (
        ended
        and continuing != ended
        and ended in record.workflow.approvals
        and (ended == SPECIFICATION or record.object_critics(ended))
    ):
        return f"approve the {ended}"
    if record.workflow.read_point(completed=completed, successor=successor):
        return "read point: nothing to approve"
    return ""


def override_problems(override: Any) -> list[str]:
    """Every way a workspace's `stops` override is malformed; [] when valid."""
    if override in (None, {}):
        return []
    if not isinstance(override, dict):
        return ["stops must be a map of stop keys"]
    problems: list[str] = []
    known = (*_HOLD_KEYS, "finding_decisions", "questions")
    for key in sorted(set(override) - set(known)):
        problems.append(f"stops key {key!r} is not one of {known}")
    for key in _HOLD_KEYS:
        if key in override:
            problems += _stage_list_problems(override[key], f"stops.{key}")
    problems += _decision_problems(override, "stops")
    return problems


def timeline_stage_ids() -> tuple[str, ...]:
    """Read shared stage IDs without changing module initialization order."""
    from adlc import workflow_rules

    return tuple(workflow_rules.STAGE_IDS)


def _stage_list_problems(value: Any, where: str) -> list[str]:
    if not _is_str_list(value):
        return [f"{where} must be a list of stage ids"]
    return [
        f"{where} {stage!r} is not a stage id"
        for stage in value
        if stage not in timeline_stage_ids()
    ]


def _decision_problems(body: dict[str, Any], where: str) -> list[str]:
    """The finding-decision and question keys, checked for an entry or an override."""
    problems: list[str] = []
    finding_decisions = body.get("finding_decisions")
    if finding_decisions is not None and not isinstance(finding_decisions, dict):
        problems.append(f"{where}.finding_decisions must be a map")
    elif isinstance(finding_decisions, dict):
        for key in sorted(set(finding_decisions) - set(_FINDING_DECISION_KEYS)):
            problems.append(
                f"{where}.finding_decisions key {key!r} is not one of "
                f"{_FINDING_DECISION_KEYS}"
            )
        problems += _severity_problems(finding_decisions, where)
        problems += _class_problems(
            finding_decisions.get("ask_classes"), f"{where}.finding_decisions"
        )
    questions = body.get("questions")
    if questions is not None and not isinstance(questions, dict):
        problems.append(f"{where}.questions must be a map")
    elif isinstance(questions, dict):
        for key in sorted(set(questions) - {"ask_classes"}):
            problems.append(f"{where}.questions key {key!r} is not 'ask_classes'")
        classes = questions.get("ask_classes")
        problems += _class_problems(classes, f"{where}.questions")
        if _is_str_list(classes) and SECURITY not in classes:
            problems.append(
                f"{where}.questions.ask_classes omits {SECURITY!r}: a security "
                "question always reaches the user"
            )
    return problems


def _severity_problems(finding_decisions: dict[str, Any], where: str) -> list[str]:
    problems: list[str] = []
    severities = finding_decisions.get("ask_severity")
    if severities is not None:
        if not _is_str_list(severities):
            problems.append(
                f"{where}.finding_decisions.ask_severity must be a list of severities"
            )
        else:
            for word in severities:
                if word not in SEVERITIES:
                    problems.append(
                        f"{where}.finding_decisions.ask_severity {word!r} is not one "
                        f"of {SEVERITIES}"
                    )
    threshold = finding_decisions.get("ask_on_defer_or_reject_from")
    if threshold is not None and threshold not in ("", *SEVERITIES):
        problems.append(
            f"{where}.finding_decisions.ask_on_defer_or_reject_from {threshold!r} is "
            f"not one of {SEVERITIES} or empty"
        )
    return problems


def _class_problems(classes: Any, where: str) -> list[str]:
    if classes is None:
        return []
    if not _is_str_list(classes):
        return [f"{where}.ask_classes must be a list of decision classes"]
    return [
        f"{where}.ask_classes {klass!r} is not one of {lifecycle.DECISION_CLASSES}"
        for klass in classes
        if klass not in lifecycle.DECISION_CLASSES
    ]


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def route_problems(body: Any, lifecycle_flow: Flow) -> list[str]:
    """Every way one route entry is malformed; [] when valid.

    The shared file is the one every feature runs under and the file an
    operator tunes, so an edit that drops a key or misspells a stage would
    otherwise load as "run nothing". An entry states only the stages after the
    specification and never a security critic or the trial, because
    `for_record` adds those three, and a second writer would add them twice.
    """
    if not isinstance(body, dict):
        return ["the entry is not a map"]
    problems = [f"{key} is missing" for key in _ROUTE_KEYS if key not in body]
    problems += [
        f"key {key!r} is not one of {_ROUTE_KEYS}"
        for key in body
        if key not in _ROUTE_KEYS
    ]
    stages = body.get("stages")
    if "stages" in body and not _is_str_list(stages):
        problems.append("stages must be a list of stage ids")
    elif _is_str_list(stages):
        for stage in stages:
            if stage not in lifecycle_flow.stages:
                problems.append(f"stages {stage!r} is not a stage of the flow")
            elif stage in lifecycle_flow.security_critics:
                problems.append(
                    f"stages {stage!r} is a security critic, which the risk class adds"
                )
            elif stage == SPECIFICATION:
                problems.append(
                    f"stages {stage!r} always runs first, so no entry names it"
                )
            elif stage == ACCEPT:
                problems.append(
                    f"stages {stage!r} is the trial, which the stops entry adds"
                )
    return problems


def stops_entry_problems(body: Any, lifecycle_flow: Flow) -> list[str]:
    """Every way one stops entry is malformed; [] when valid.

    An entry states every key, where an override states only what it changes.
    Its approvals name objects or the merge, never `code`: the accepted trial
    is the code approval, so a second code question would ask the operator
    what they just answered.
    """
    if not isinstance(body, dict):
        return ["the entry is not a map"]
    problems = [f"{key} is missing" for key in _STOPS_KEYS if key not in body]
    problems += [
        f"key {key!r} is not one of {_STOPS_KEYS}"
        for key in body
        if key not in _STOPS_KEYS
    ]
    problems += [
        f"{key} must be true or false"
        for key in _SWITCHES
        if key in body and not isinstance(body[key], bool)
    ]
    problems += [
        problem.removeprefix("entry.") for problem in _decision_problems(body, "entry")
    ]
    finding_decisions = body.get("finding_decisions")
    if isinstance(finding_decisions, dict):
        for key in _FINDING_DECISION_KEYS:
            if key not in finding_decisions:
                problems.append(f"finding_decisions.{key} is missing")
    questions = body.get("questions")
    if isinstance(questions, dict) and "ask_classes" not in questions:
        problems.append("questions.ask_classes is missing")
    approvals = body.get("approvals")
    if "approvals" in body and not _is_str_list(approvals):
        problems.append("approvals must be a list of objects")
    elif _is_str_list(approvals):
        known = (
            *(
                name
                for name in lifecycle_flow.authors
                if name not in lifecycle_flow.acceptance
            ),
            MERGE,
        )
        for name in approvals:
            if name in lifecycle_flow.acceptance:
                problems.append(
                    f"approvals {name!r} is approved by its trial, never by a "
                    "separate approval"
                )
            elif name not in known:
                problems.append(f"approvals {name!r} is not one of {list(known)}")
    return problems


def _merged(base: Workflow, override: dict[str, Any]) -> Workflow:
    problems = override_problems(override)
    if problems:
        raise StateError(
            "the workspace `stops` override is malformed: " + "; ".join(problems),
            "repair it with `./adlc stops <slug> …`; a key that command does not "
            "write came from an edit outside `./adlc`, so revert that edit of "
            "`adlc.yml` with Git, then run `./adlc validate`",
        )
    decisions_override = override.get("finding_decisions") or {}
    questions_override = override.get("questions") or {}
    return replace(
        base,
        hold_after=tuple(override.get("hold_after", base.hold_after)),
        hold_before=tuple(override.get("hold_before", base.hold_before)),
        finding_decisions=FindingDecisions(
            ask_severity=tuple(
                decisions_override.get(
                    "ask_severity", base.finding_decisions.ask_severity
                )
            ),
            ask_classes=tuple(
                decisions_override.get(
                    "ask_classes", base.finding_decisions.ask_classes
                )
            ),
            ask_on_defer_or_reject_from=str(
                decisions_override.get(
                    "ask_on_defer_or_reject_from",
                    base.finding_decisions.ask_on_defer_or_reject_from,
                )
            ),
        ),
        ask_question_classes=tuple(
            questions_override.get("ask_classes", base.ask_question_classes)
        ),
    )


def label(state: dict[str, Any]) -> str:
    """The record's two entries in one phrase, as the headers print them."""
    chosen = state.get("workflow")
    chosen = chosen if isinstance(chosen, dict) else {}
    return (
        f"workflow {normalize_route(route_value(chosen)) or '(not yet calculated)'} / "
        f"{chosen.get('stops') or '(not yet calculated)'}"
    )


def explicit_parts(state: dict[str, Any]) -> frozenset[str]:
    """Read operator workflow selections from their existing decision rows."""
    return frozenset(
        "route" if part == "reviews" else part
        for decision in state.get("decisions") or []
        if isinstance(decision, dict)
        and decision.get("question") == "workflow"
        and decision.get("decided_by") == "user"
        for clause in str(decision.get("decision") or "").split(";")
        for part in ("route", "reviews", "stops")
        if clause.strip().startswith(part + " ")
    )


def amendments(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        entry for entry in state.get("spec_amendments") or [] if isinstance(entry, dict)
    ]


def is_behaviour(entry: dict[str, Any]) -> bool:
    """Whether an amendment changes behaviour: anything but a stored `wording`."""
    return entry.get("effect") != WORDING


def product_rule_amendments(
    state: dict[str, Any],
    *,
    root: Path | None = None,
    specifications: Sequence[str] | None = None,
) -> list[str]:
    """The ids of the behaviour amendments to an authoritative specification."""
    if specifications is None:
        if root is not None:
            from adlc import config

            names: Sequence[str] = config.load_config(root).paths.specifications
        else:
            names = ()
    else:
        names = specifications
    if not names:
        return []
    return [
        str(entry.get("id"))
        for entry in amendments(state)
        if is_behaviour(entry)
        and any(name in str(entry.get("document") or "") for name in names)
    ]


def next_critic(state: dict[str, Any], position: str) -> str:
    """The first critic the record runs after a flow position, or "" when none
    remains or the position is not a flow stage."""
    record = for_record(state)
    if position not in record.flow.stages:
        return ""
    critics = {c for names in record.flow.critics.values() for c in names}
    following = record.flow.stages[record.flow.stages.index(position) + 1 :]
    return next((s for s in following if s in record.stages and s in critics), "")


def amendment_judge(state: dict[str, Any], entry: dict[str, Any]) -> str:
    """The critic that judges one amendment: the first critic the record runs
    after the entry's declaration position, or "" when none remains.

    An entry written before `declared_in` existed reads as declared at the
    specification, whose critic every such active record has.
    """
    return next_critic(state, str(entry.get("declared_in") or SPECIFICATION))


def render_lines(state: dict[str, Any], *, root: Path | None = None) -> list[str]:
    """The one block every reader prints: the workflow, its stages and
    approvals, the read points and every override, and what it asks."""
    record = for_record(state)
    workflow = effective(state, root=root)
    chosen = state.get("workflow")
    chosen = chosen if isinstance(chosen, dict) else {}
    pending = {
        part: ""
        if (route_value(chosen) if part == "route" else chosen.get(part))
        else " (until the specification completes)"
        for part in ("route", "stops")
    }
    lines = [
        f"Workflow: route {workflow.route}{pending['route']} · "
        f"stops {workflow.stops}{pending['stops']} · "
        f"stages {', '.join(record.stages) or 'none'} · "
        f"approvals {', '.join(workflow.approvals) or 'none'}"
    ]
    lines += calculation_lines(state)
    points: list[str] = []
    if workflow.hold_after:
        points.append("after " + ", ".join(workflow.hold_after))
    if workflow.hold_before:
        points.append("before " + ", ".join(workflow.hold_before))
    if points:
        lines.append("Read points (nothing to approve): " + " · ".join(points))
    overrides = [
        f"{key} {state[key]}" for key in ("stops", "runners") if state.get(key)
    ]
    if overrides:
        lines.append("Overrides: " + "; ".join(overrides))
    finding_decisions = workflow.finding_decisions
    asks = [*finding_decisions.ask_severity, *finding_decisions.ask_classes]
    if finding_decisions.ask_on_defer_or_reject_from:
        asks.append(
            f"defer/reject from {finding_decisions.ask_on_defer_or_reject_from}"
        )
    lines.append(
        "Asks: finding decisions "
        + (", ".join(asks) if asks else "nothing")
        + " · questions "
        + (
            ", ".join(workflow.ask_question_classes)
            if workflow.ask_question_classes
            else "nothing"
        )
    )
    return lines
