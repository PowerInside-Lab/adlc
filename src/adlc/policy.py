"""The model policy: which harness, model, and effort each stage class gets.

`references/model-policy.yml` is the one owner of that data, and this module is
its only reader. The prose in `references/model-policy.md` states the rules and
points here; it holds no table, because a table parsed out of prose broke twice
in ways nothing reported — a two-word effort read as one word, and a rank that
existed only for values that happened to appear in a cell.

Each harness carries its own spellings. A recorded model id matches the longest
`family` that prefixes it, and an effort matches its scale exactly, so the
lifecycle classifies `claude-fable-5-2` at `xhigh` without a second copy of
either name.

A missing or malformed file is a refusal, never a default: a policy that loaded
as "no harness" would leave every run unclassifiable and every launch
impossible, and neither failure announces itself.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from adlc import execution, resources, workflow_rules, workspace
from adlc.state import StateError

#: Materialized path for the model policy reference.
POLICY_PATH = ".adlc/local/share/adlc/references/model-policy.yml"

#: The stage classes, weakest first. The order is the comparison: a model or an
#: effort listed for a stronger class satisfies every class below it.
CLASS_ORDER: tuple[str, ...] = ("light", "build", "review")

#: A feature's complexity, weakest first; the record validator owns the
#: vocabulary. A record without the key reads as the last, `complex`, which
#: is the one column that keeps every earlier record's meaning.
COMPLEXITY_ORDER: tuple[str, ...] = execution.COMPLEXITIES
UNSTATED_COMPLEXITY = "complex"

#: Request levels for a Lead or a specification author, weakest first. The words
#: differ from the complexity values, so no reader takes the need for the
#: feature complexity, which exists only when the specification is finished.
SPECIFICATION_NEEDS: tuple[str, ...] = (
    "bounded",
    "ordinary",
    "substantial",
    "exceptional",
)
#: The assessment's answer when the request establishes no need; the selection
#: then takes the policy's fallback need with the source `fallback`.
INSUFFICIENT_EVIDENCE = "insufficient-evidence"
#: Who chose a saved specification selection: the operator's explicit model or
#: effort, the coordinator's judged need, or the fallback need.
SPECIFICATION_SOURCES: tuple[str, ...] = ("operator", "assessment", "fallback")

#: The provider a model belongs to when no family covers it.
UNKNOWN = "unknown"

_PLACEHOLDER = re.compile(r"\{([a-z]+)\}")
_PLACEHOLDERS = frozenset({"model", "effort"})


@dataclass(frozen=True)
class ModelFamily:
    family: str
    provider: str
    efforts: tuple[str, ...] = ()
    default_effort: str = ""
    exact: bool = False


@dataclass(frozen=True)
class Candidate:
    model: str
    effort: str


@dataclass(frozen=True)
class Harness:
    """One tool: how it is launched, what it runs, and what each cell wants.

    `candidates` maps a stage class, then a feature complexity, to the one
    candidate of that cell. `specification` maps a specification need to the
    specification author's candidate. `plan` maps complexity to the plan
    author's candidate. `spec_review` maps complexity to the specification
    critic's candidate. `plan_review` maps complexity to the plan critic's
    candidate; a harness without it reviews plans at its ordinary review
    cells. Build harnesses must state both author maps.
    """

    tool: str
    command: str
    launch: tuple[str, ...]
    models: tuple[ModelFamily, ...]
    efforts: tuple[str, ...]
    candidates: dict[str, dict[str, Candidate]] = field(default_factory=dict)
    specification: dict[str, Candidate] = field(default_factory=dict)
    plan: dict[str, Candidate] = field(default_factory=dict)
    spec_review: dict[str, Candidate] = field(default_factory=dict)
    plan_review: dict[str, Candidate] = field(default_factory=dict)
    headless: tuple[str, ...] = ()
    resume: tuple[str, ...] = ()
    orca_agent: str = ""
    coordinator_launch: tuple[str, ...] = ()
    #: The model and effort of an operator's coordinator choice that names
    #: this harness without them; None when the policy states none.
    coordinator_default: Candidate | None = None
    specification_default_effort: str = ""
    #: The context in tokens a session of this harness holds before it
    #: compacts, where its log states no window; 0 when the log states one.
    context_limit: int = 0
    #: The model family an automatic candidate takes, by the family of its
    #: model, when that model's quota windows are at the cutoff and the
    #: route's have room (`stage_selection.routed`).
    quota_routes: dict[str, str] = field(default_factory=dict)

    def candidate(self, stage_class: str, complexity: str) -> Candidate | None:
        """The candidate of one (class × complexity) cell, or None."""
        if stage_class == "plan":
            return self.plan.get(complexity)
        if stage_class == "spec-review":
            return self.spec_review.get(complexity)
        if stage_class == "plan-review" and self.plan_review:
            return self.plan_review.get(complexity)
        if stage_class == "plan-review":
            stage_class = "review"
        return self.candidates.get(stage_class, {}).get(complexity)

    def family_of(self, model: str) -> ModelFamily | None:
        """The longest family that prefixes `model`, or None."""
        wanted = normalize_model(model)
        matches = [
            f
            for f in self.models
            if wanted == f.family or (not f.exact and wanted.startswith(f.family))
        ]
        if not matches:
            return None
        return max(matches, key=lambda f: len(f.family))

    def supports(self, model: str, effort: str) -> bool:
        family = self.family_of(model)
        return family is not None and effort.strip().lower() in (
            family.efforts or self.efforts
        )

    def model_rank(self, model: str) -> int:
        """The family's position in the scale; -1 when no family covers it."""
        family = self.family_of(model)
        if not self.candidates:
            return -1
        return -1 if family is None else self.models.index(family)

    def effort_rank(self, effort: str) -> int:
        """The effort's position in the scale; -1 when it is not on it."""
        wanted = effort.strip().lower()
        return self.efforts.index(wanted) if wanted in self.efforts else -1

    def route(self, candidate: Candidate) -> Candidate | None:
        """The quota route of `candidate`: the routed family at the same
        effort, else at the nearest lower effort it supports, else at its
        lowest; None when the candidate's family has no route."""
        family = self.family_of(candidate.model)
        target = self.quota_routes.get(family.family) if family else None
        routed = self.family_of(target) if target else None
        if routed is None:
            return None
        supported = routed.efforts or self.efforts
        lower = [
            effort
            for effort in supported
            if self.effort_rank(effort) <= self.effort_rank(candidate.effort)
        ]
        effort = max(lower, key=self.effort_rank) if lower else supported[0]
        return Candidate(routed.family, effort)

    def launch_argv(self, model: str, effort: str) -> tuple[str, ...]:
        """The complete command line, as arguments: the executable first."""
        return (self.command, *_substituted(self.launch, model, effort, {}))

    def headless_argv(self, model: str, effort: str, prompt: str) -> tuple[str, ...]:
        """A critic's process argv, the brief as one argument; () without one."""
        if not self.headless:
            return ()
        if not self.supports(model, effort):
            raise StateError(
                f"unsupported model/effort pair for {self.tool}",
                "choose a supported model and effort before launch",
            )
        return (
            self.command,
            *_substituted(self.headless, model, effort, {"{prompt}": prompt}),
        )

    def resume_argv(self, model: str, effort: str, session: str) -> tuple[str, ...]:
        """An author session reopened by id in a terminal; () without one."""
        if not self.resume:
            return ()
        return (
            self.command,
            *_substituted(self.resume, model, effort, {"{session}": session}),
        )


def _substituted(
    items: tuple[str, ...], model: str, effort: str, whole: dict[str, str]
) -> tuple[str, ...]:
    """`{model}` and `{effort}` inside items; a whole-item placeholder whole.

    The prompt and the session id replace an item entirely, after the other
    substitutions, so text inside them is never read as a placeholder.
    """
    return tuple(
        (
            whole[item]
            if item in whole
            else item.replace("{model}", model).replace("{effort}", effort)
        )
        for item in items
    )


#: The chooser `tool` that is TypeSafe's Jev API rather than a harness: it
#: answers one choice question over HTTP and has no effort setting.
JEV_CHOOSER = "jev"


@dataclass(frozen=True)
class ChooserCandidate:
    """One candidate for a closed question. Jev has no effort setting."""

    tool: str
    model: str
    effort: str


@dataclass(frozen=True)
class Coordinator:
    """The coordinator's identity, separate from workers."""

    tool: str
    model: str
    effort: str


@dataclass(frozen=True)
class Policy:
    build_harness: tuple[str, ...]
    reviewers: tuple[str, ...]
    harnesses: dict[str, Harness] = field(default_factory=dict)
    #: Complexity and workflow share an order. Lead startup has its own.
    chooser: tuple[ChooserCandidate, ...] = ()
    lead_assessors: tuple[ChooserCandidate, ...] = ()

    #: The coordinator candidates, in order: a new session without the
    #: operator's choice opens on the first one below the quota cutoff.
    coordinator: tuple[Coordinator, ...] = ()
    #: The need a specification without a saved selection takes.
    specification_fallback: str = ""
    lead_tiebreak: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def lead_order(self, role: str, tools: tuple[str, ...]) -> tuple[str, ...]:
        """Reorder only the supplied automatic candidates for a final tie."""
        order = self.lead_tiebreak.get(role, ())
        rank = {tool: index for index, tool in enumerate(order)}
        return tuple(sorted(tools, key=lambda tool: rank.get(tool, len(order))))

    @property
    def author_harnesses(self) -> tuple[str, ...]:
        """Harnesses with all author candidates, including explicit choices.

        `build_harness` alone controls automatic author rotation.
        """
        return tuple(
            tool
            for tool, harness in self.harnesses.items()
            if set(harness.specification) == set(SPECIFICATION_NEEDS)
            and set(harness.plan) == set(COMPLEXITY_ORDER)
            and harness.candidates
        )

    def harness(self, tool: str) -> Harness | None:
        return self.harnesses.get(tool)

    def provider_of(self, tool: str, model: str) -> str:
        """The provider of `model` under `tool`, or `unknown`.

        A harness name alone never names a provider: a harness can reach more
        than one, so the family the effective model belongs to decides.
        """
        harness = self.harnesses.get(tool)
        if harness is None:
            return UNKNOWN
        family = harness.family_of(model)
        return UNKNOWN if family is None else family.provider

    def candidate(
        self, tool: str, stage_class: str, complexity: str
    ) -> Candidate | None:
        harness = self.harnesses.get(tool)
        return None if harness is None else harness.candidate(stage_class, complexity)

    def specification_candidate(self, tool: str, need: str) -> Candidate | None:
        """The specification author's candidate of one need on `tool`, or None."""
        harness = self.harnesses.get(tool)
        return None if harness is None else harness.specification.get(need)

    def launch_argv(self, tool: str, model: str, effort: str) -> tuple[str, ...]:
        harness = self.harnesses.get(tool)
        if harness is None:
            raise StateError(
                f"harness {tool!r} is not in the policy",
                f"add it to {POLICY_PATH} or choose one of {sorted(self.harnesses)}",
            )
        return harness.launch_argv(model, effort)


def normalize_model(text: str) -> str:
    """`GPT 6 Astra` and `` `gpt-6-astra` `` are the same model."""
    return re.sub(r"[\s_]+", "-", text.strip().strip("`").strip()).lower()


def _read_policy_text(_root: Path) -> str:
    return resources.read_reference("model-policy.yml")


def load(root: Path) -> Policy:
    """The bundled model policy, or a refusal that names the file and every problem."""
    try:
        text = _read_policy_text(root)
    except OSError as error:
        raise StateError(
            f"the model policy is not readable: {POLICY_PATH} ({error})",
            f"restore {POLICY_PATH}",
        ) from error
    # Loaded policies have mutable dictionaries. Return independent values
    # while parsing and validating each exact policy text only once.
    return copy.deepcopy(_parse_policy(text))


@lru_cache(maxsize=8)
def _parse_policy(text: str) -> Policy:
    try:
        body = workspace.parse_yaml(text)
    except yaml.YAMLError as error:
        raise StateError(
            f"the model policy does not parse: {POLICY_PATH} ({error})",
            f"repair {POLICY_PATH}",
        ) from error
    problems = problems_of(body)
    if problems:
        raise StateError(
            f"the model policy {POLICY_PATH} is malformed: " + "; ".join(problems),
            f"repair {POLICY_PATH}",
        )
    return _parsed(body)


def problems_of(body: Any) -> list[str]:
    """Every way the file can be wrong, each named by its field.

    Model and effort ids keep the record's token rule, because they are written
    into `adlc.yml` by every completion; launch items are only strings without
    NUL bytes, because the driver quotes the complete argv at the shell and a
    stricter alphabet here would reject a valid path.
    """
    if not isinstance(body, dict):
        return ["the policy is not a map"]
    problems: list[str] = []
    harnesses = body.get("harnesses")
    if not isinstance(harnesses, dict) or not harnesses:
        problems.append("harnesses must be a non-empty map")
        harnesses = {}
    known = [str(tool) for tool in harnesses]
    for tool, spec in harnesses.items():
        problems += _harness_problems(str(tool), spec)
    build = body.get("build_harness")
    problems += _tool_list_problems("build_harness", build, known, nonempty=True)
    # A build harness can author a specification, so it states the candidates.
    for tool in build if isinstance(build, list) else []:
        spec = harnesses.get(tool) if isinstance(tool, str) else None
        if isinstance(spec, dict) and "specification" not in spec:
            problems.append(
                f"harnesses.{tool}.specification must state exactly "
                f"{list(SPECIFICATION_NEEDS)}: {tool} is a build harness"
            )
        if isinstance(spec, dict) and "plan" not in spec:
            problems.append(
                f"harnesses.{tool}.plan must state exactly "
                f"{list(COMPLEXITY_ORDER)}: {tool} is a build harness"
            )
    fallback = body.get("specification_fallback")
    if fallback not in SPECIFICATION_NEEDS:
        problems.append(
            f"specification_fallback {fallback!r} is not one of "
            f"{list(SPECIFICATION_NEEDS)}"
        )
    reviewers = body.get("reviewers")
    if not isinstance(reviewers, list) or not reviewers:
        problems.append("reviewers must be a non-empty list")
    else:
        for item in reviewers:
            if not isinstance(item, str) or item not in known:
                problems.append(f"reviewers entry {item!r} is not one of {known}")
        if len(set(reviewers)) != len(reviewers):
            problems.append("reviewers lists a harness twice")
    ties = body.get("lead_tiebreak", {})
    if not isinstance(ties, dict):
        problems.append("lead_tiebreak must be a map")
    else:
        for role, tools in ties.items():
            if role not in (*SPECIFICATION_NEEDS, "review"):
                problems.append(f"lead_tiebreak has unknown key {role!r}")
                continue
            pool = reviewers if role == "review" else build
            if isinstance(pool, list):
                problems += _tool_list_problems(
                    f"lead_tiebreak.{role}", tools, pool, nonempty=True
                )
    configured = body.get("coordinator")
    if configured is not None and (not isinstance(configured, list) or not configured):
        problems.append("coordinator must be a non-empty list")
        configured = None
    for index, entry in enumerate(configured or ()):
        at = f"coordinator[{index}]"
        if not isinstance(entry, dict):
            problems.append(f"{at} is not a map")
            continue
        for key in set(entry) - {"tool", "model", "effort"}:
            problems.append(
                f"{at} key {key!r} is not an identity field; native launches belong to harnesses"
            )
        tool = entry.get("tool")
        spec = harnesses.get(tool) if isinstance(tool, str) else None
        if not isinstance(spec, dict):
            problems.append(f"{at}.tool must name a policy harness")
            continue
        families = [
            normalize_model(str(m.get("family")))
            for m in spec.get("models") or []
            if isinstance(m, dict)
        ]
        problems += _candidate_problems(at, entry, families, spec.get("efforts") or [])
        if not spec.get("coordinator_launch"):
            problems.append(f"{at}.tool has no native coordinator launch")
    automatic = [
        *(build if isinstance(build, list) else []),
        *(reviewers if isinstance(reviewers, list) else []),
        *(entry.get("tool") for entry in configured or () if isinstance(entry, dict)),
    ]
    for name in ("chooser", "lead_assessors"):
        candidates = body.get(name, [])
        if not isinstance(candidates, list):
            problems.append(f"{name} must be a list")
            continue
        problems += _chooser_problems(name, candidates, harnesses)
        automatic.extend(c.get("tool") for c in candidates if isinstance(c, dict))
    for tool in automatic:
        spec = harnesses.get(tool) if isinstance(tool, str) else None
        if isinstance(spec, dict) and spec.get("candidates") == {}:
            problems.append(
                f"harnesses.{tool}.candidates is empty: explicit-only harnesses cannot be automatic defaults"
            )
    return problems


def _chooser_problems(
    name: str, chooser: list[Any], harnesses: dict[Any, Any]
) -> list[str]:
    """Each chooser is Jev, or runs headless on a policy harness at one of its
    cells' kind of value: a model of its families and an effort on its scale."""
    problems: list[str] = []
    for index, entry in enumerate(chooser):
        at = f"{name}[{index}]"
        if not isinstance(entry, dict):
            problems.append(f"{at} is not a map")
            continue
        tool = entry.get("tool")
        if tool == JEV_CHOOSER:
            model = entry.get("model")
            if not (isinstance(model, str) and model.startswith("jev-")):
                problems.append(f"{at}.model must name a Jev model (jev-<version>)")
            if entry.get("effort") not in (None, ""):
                problems.append(f"{at}.effort must be absent: Jev has no effort")
            continue
        spec = harnesses.get(tool) if isinstance(tool, str) else None
        if not isinstance(spec, dict):
            problems.append(f"{at}.tool {tool!r} is not a harness of this policy")
            continue
        if not spec.get("headless"):
            problems.append(
                f"{at}.tool {tool!r} has no headless argv, so it cannot run once "
                "as a process"
            )
        families = [
            normalize_model(str(item.get("family")))
            for item in spec.get("models") or []
            if isinstance(item, dict)
        ]
        efforts = [str(e) for e in spec.get("efforts") or []]
        problems += _candidate_problems(at, entry, families, efforts)
    return problems


def _harness_problems(tool: str, spec: Any) -> list[str]:
    where = f"harnesses.{tool}"
    if tool not in execution.TOOLS:
        return [f"{where} is not one of the recorded tools {execution.TOOLS}"]
    if not isinstance(spec, dict):
        return [f"{where} is not a map"]
    problems: list[str] = []
    command = spec.get("command")
    if "orca_agent" in spec and spec["orca_agent"] not in (
        "claude",
        "codex",
        "antigravity",
    ):
        problems.append(f"{where}.orca_agent must be claude, codex, or antigravity")
    if not _is_argument(command):
        problems.append(f"{where}.command must be a string without NUL bytes")
    if "context_limit" in spec and not (
        type(spec["context_limit"]) is int and spec["context_limit"] > 0
    ):
        problems.append(f"{where}.context_limit must be a positive integer")
    problems += _argv_problems(f"{where}.launch", spec.get("launch"), "")
    for key, whole in (
        ("headless", "{prompt}"),
        ("resume", "{session}"),
        # Codex assigns its thread id after launch; the other CLIs accept ours.
        ("coordinator_launch", "" if tool == "codex" else "{session}"),
    ):
        if key in spec:
            problems += _argv_problems(f"{where}.{key}", spec.get(key), whole)
    families: list[str] = []
    models = spec.get("models")
    if not isinstance(models, list) or not models:
        problems.append(f"{where}.models must be a non-empty list")
    else:
        for item in models:
            if not isinstance(item, dict):
                problems.append(f"{where}.models entry {item!r} is not a map")
                continue
            family, provider = item.get("family"), item.get("provider")
            if not isinstance(family, str) or not execution.MODEL_TOKEN.fullmatch(
                family
            ):
                problems.append(
                    f"{where}.models family {family!r} is not a model token"
                )
            else:
                families.append(normalize_model(family))
            if "exact" in item and not isinstance(item["exact"], bool):
                problems.append(f"{where}.models exact must be boolean")
            if not isinstance(provider, str) or not execution.SOURCE_TOKEN.fullmatch(
                provider
            ):
                problems.append(
                    f"{where}.models provider {provider!r} is not a provider token"
                )
    efforts = spec.get("efforts")
    if (
        not isinstance(efforts, list)
        or not efforts
        or not all(
            isinstance(e, str) and execution.MODEL_TOKEN.fullmatch(e) for e in efforts
        )
    ):
        problems.append(f"{where}.efforts must be a non-empty list of effort tokens")
        efforts = []
    if (
        "specification_default_effort" in spec
        and spec["specification_default_effort"] not in efforts
    ):
        problems.append(
            f"{where}.specification_default_effort must be on the harness scale"
        )
    for item in models if isinstance(models, list) else []:
        if not isinstance(item, dict):
            continue
        supported = item.get("efforts", efforts)
        if (
            not isinstance(supported, list)
            or not supported
            or any(e not in efforts for e in supported)
        ):
            problems.append(
                f"{where}.models supported efforts must be a non-empty subset of the harness scale"
            )
        if "default_effort" in item and (
            not isinstance(supported, list) or item["default_effort"] not in supported
        ):
            problems.append(f"{where}.models default_effort must be supported")
    if "coordinator_default" in spec:
        if not spec.get("coordinator_launch"):
            problems.append(
                f"{where}.coordinator_default needs a native coordinator launch"
            )
        problems += _candidate_problems(
            f"{where}.coordinator_default",
            spec["coordinator_default"],
            families,
            efforts,
        )
    routes = spec.get("quota_routes", {})
    if not isinstance(routes, dict) or any(
        not isinstance(source, str)
        or not isinstance(target, str)
        or normalize_model(source) not in families
        or normalize_model(target) not in families
        or normalize_model(target) in map(normalize_model, routes)
        for source, target in routes.items()
    ):
        problems.append(
            f"{where}.quota_routes must map families of the harness to other "
            "families of it that have no route"
        )
    for name, keys in (
        ("specification", SPECIFICATION_NEEDS),
        ("plan", COMPLEXITY_ORDER),
        ("spec_review", COMPLEXITY_ORDER),
        ("plan_review", COMPLEXITY_ORDER),
    ):
        if name not in spec:
            if name == "spec_review" and spec.get("candidates"):
                problems.append(f"{where}.{name} must state exactly {list(keys)}")
            continue
        cells = spec[name]
        at = f"{where}.{name}"
        if not isinstance(cells, dict) or sorted(cells) != sorted(keys):
            problems.append(f"{at} must state exactly {list(keys)}")
        else:
            for key, candidate in cells.items():
                problems += _candidate_problems(
                    f"{at}.{key}", candidate, families, efforts
                )
    candidates = spec.get("candidates")
    if candidates != {} and (
        not isinstance(candidates, dict) or sorted(candidates) != sorted(CLASS_ORDER)
    ):
        problems.append(f"{where}.candidates must state exactly {list(CLASS_ORDER)}")
        return problems
    for stage_class, cells in candidates.items():
        at = f"{where}.candidates.{stage_class}"
        if not isinstance(cells, dict) or sorted(cells) != sorted(COMPLEXITY_ORDER):
            problems.append(f"{at} must state exactly {list(COMPLEXITY_ORDER)}")
            continue
        for complexity, candidate in cells.items():
            problems += _candidate_problems(
                f"{at}.{complexity}", candidate, families, efforts
            )
    for cells in [
        *(
            spec.get(name) or {}
            for name in ("specification", "plan", "spec_review", "plan_review")
        ),
        *candidates.values(),
        {"coordinator_default": spec.get("coordinator_default")},
    ]:
        if not isinstance(cells, dict):
            continue
        for cell in cells.values():
            if not isinstance(cell, dict) or not isinstance(cell.get("model"), str):
                continue
            matching = [
                m
                for m in models or []
                if isinstance(m, dict)
                and isinstance(m.get("family"), str)
                and normalize_model(cell["model"]).startswith(m["family"])
            ]
            family = max(matching, key=lambda m: len(m["family"]), default={})
            if (
                (
                    family.get("exact")
                    and normalize_model(cell["model"]) != family.get("family")
                )
                or not isinstance(family.get("efforts", efforts), list)
                or cell.get("effort") not in family.get("efforts", efforts)
            ):
                problems.append(f"{where} candidate effort is unsupported by its model")
    return problems


def _candidate_problems(
    at: str, candidate: Any, families: list[str], efforts: list[str]
) -> list[str]:
    """One `{model, effort}` pair: a model of the harness, on its effort scale."""
    if not isinstance(candidate, dict):
        return [f"{at} is not a map"]
    problems: list[str] = []
    model = candidate.get("model")
    if not isinstance(model, str) or not any(
        normalize_model(model).startswith(f) for f in families
    ):
        problems.append(f"{at}.model {model!r} matches none of the harness families")
    effort = candidate.get("effort")
    if not isinstance(effort, str) or effort not in efforts:
        problems.append(f"{at}.effort {effort!r} is not on the harness scale")
    return problems


def _argv_problems(where: str, argv: Any, whole: str) -> list[str]:
    """An argument list with only known placeholders; `whole`, when named, as
    exactly one whole item."""
    if not isinstance(argv, list) or not all(_is_argument(x) for x in argv):
        return [f"{where} must be a list of strings without NUL bytes"]
    problems: list[str] = []
    allowed = _PLACEHOLDERS | ({whole.strip("{}")} if whole else set())
    for item in argv:
        unknown = set(_PLACEHOLDER.findall(item)) - allowed
        if unknown:
            problems.append(
                f"{where} item {item!r} uses an unknown placeholder {sorted(unknown)}"
            )
        elif whole and whole in item and item != whole:
            problems.append(f"{where} item {item!r} must be {whole} alone")
    if whole and argv.count(whole) != 1:
        problems.append(f"{where} must state {whole} exactly once")
    return problems


def _is_argument(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and "\0" not in value


def _candidate(cell: dict[str, Any]) -> Candidate:
    return Candidate(normalize_model(str(cell["model"])), str(cell["effort"]).lower())


def _choosers(entries: list[dict[str, Any]]) -> tuple[ChooserCandidate, ...]:
    return tuple(
        ChooserCandidate(
            str(entry["tool"]),
            normalize_model(str(entry["model"])),
            str(entry.get("effort") or "").lower(),
        )
        for entry in entries
    )


def _parsed(body: dict[str, Any]) -> Policy:
    harnesses: dict[str, Harness] = {}
    for tool, spec in body["harnesses"].items():
        harnesses[str(tool)] = Harness(
            tool=str(tool),
            command=str(spec["command"]),
            launch=tuple(str(item) for item in spec["launch"]),
            models=tuple(
                ModelFamily(
                    normalize_model(str(m["family"])),
                    str(m["provider"]),
                    tuple(m.get("efforts") or ()),
                    str(m.get("default_effort") or ""),
                    bool(m.get("exact", False)),
                )
                for m in spec["models"]
            ),
            efforts=tuple(str(e).lower() for e in spec["efforts"]),
            specification_default_effort=str(
                spec.get("specification_default_effort") or ""
            ),
            context_limit=int(spec.get("context_limit") or 0),
            candidates={
                str(stage_class): {
                    str(complexity): _candidate(cell)
                    for complexity, cell in cells.items()
                }
                for stage_class, cells in spec["candidates"].items()
            },
            specification={
                str(need): _candidate(cell)
                for need, cell in (spec.get("specification") or {}).items()
            },
            plan={
                str(complexity): _candidate(cell)
                for complexity, cell in (spec.get("plan") or {}).items()
            },
            spec_review={
                str(complexity): _candidate(cell)
                for complexity, cell in (spec.get("spec_review") or {}).items()
            },
            plan_review={
                str(complexity): _candidate(cell)
                for complexity, cell in (spec.get("plan_review") or {}).items()
            },
            headless=tuple(str(item) for item in spec.get("headless") or ()),
            resume=tuple(str(item) for item in spec.get("resume") or ()),
            orca_agent=str(spec.get("orca_agent") or ""),
            coordinator_launch=tuple(
                str(item) for item in spec.get("coordinator_launch") or ()
            ),
            coordinator_default=(
                _candidate(spec["coordinator_default"])
                if spec.get("coordinator_default")
                else None
            ),
            quota_routes={
                normalize_model(str(source)): normalize_model(str(target))
                for source, target in (spec.get("quota_routes") or {}).items()
            },
        )
    return Policy(
        build_harness=tuple(body["build_harness"]),
        reviewers=tuple(str(r) for r in body["reviewers"]),
        harnesses=harnesses,
        coordinator=tuple(
            Coordinator(str(entry["tool"]), str(entry["model"]), str(entry["effort"]))
            for entry in body.get("coordinator") or ()
        ),
        chooser=_choosers(body.get("chooser", [])),
        lead_assessors=_choosers(body.get("lead_assessors", [])),
        specification_fallback=str(body["specification_fallback"]),
        lead_tiebreak={
            role: tuple(tools) for role, tools in body.get("lead_tiebreak", {}).items()
        },
    )


def coordinator_choice(
    table: Policy, tool: str, model: str = "", effort: str = ""
) -> Coordinator:
    """The operator's coordinator choice, completed and checked against `table`.

    The one check of the feature choice and the project key, at the command,
    in `./adlc validate`, and at the coordinator start. An omitted model or
    effort takes the first `coordinator` candidate of `tool`, else the
    harness's `coordinator_default`; a harness with neither needs both.
    """
    harness = table.harness(tool)
    if harness is None or not harness.coordinator_launch:
        raise StateError(
            f"coordinator harness {tool!r} has no native coordinator launch in "
            "the policy",
            "choose one of "
            + str([t for t, h in table.harnesses.items() if h.coordinator_launch]),
        )
    default = next(
        (
            Candidate(candidate.model, candidate.effort)
            for candidate in table.coordinator
            if candidate.tool == tool
        ),
        harness.coordinator_default,
    )
    if default is None and not (model and effort):
        raise StateError(
            f"the policy states no coordinator default for {tool}",
            "pass both the coordinator model and the coordinator effort",
        )
    chosen_model = normalize_model(model or (default.model if default else ""))
    chosen_effort = (effort or (default.effort if default else "")).strip().lower()
    if not execution.MODEL_TOKEN.fullmatch(chosen_model) or not harness.supports(
        chosen_model, chosen_effort
    ):
        raise StateError(
            f"coordinator model {chosen_model!r} at effort {chosen_effort!r} is "
            f"not a choice of {tool}",
            "choose a model of that harness and an effort on its scale",
        )
    return Coordinator(tool, chosen_model, chosen_effort)


# --- the per-feature override ----------------------------------------------------


@dataclass(frozen=True)
class ModelSelection:
    """A saved feature model selection and its policy harness.

    `need` and `source` belong to the specification selection alone; the plan
    and light selections state neither.
    """

    tool: str
    model: str
    effort: str
    need: str = ""
    source: str = ""


def selection_record(selection: ModelSelection) -> dict[str, str]:
    """The stored form of a selection, without an empty `need` or `source`.

    The one writer of the stored map: a key that states nothing would make the
    record validator refuse the light selection and an operator's selection.
    """
    return {
        key: value
        for key, value in asdict(selection).items()
        if value or key not in ("need", "source")
    }


@dataclass(frozen=True)
class Runners:
    """A feature's own harness choice: the build harness and the reviewer list.

    Both are optional; an absent value inherits the shared policy. It is stored
    as the optional `runners` key of `adlc.yml`, written by `./adlc runners`,
    because a choice held only in a driver's arguments is lost at its restart
    and invisible to a manual session, which would then pick another reviewer.
    """

    build: str = ""
    review: tuple[str, ...] = ()
    specification: ModelSelection | None = None
    plan: ModelSelection | None = None
    light: ModelSelection | None = None
    review_model: ModelSelection | None = None
    stages: dict[str, ModelSelection] = field(default_factory=dict)
    excluded: tuple[str, ...] = ()
    #: The operator's coordinator choice; it wins over the project key.
    coordinator: ModelSelection | None = None

    def stage_selection(self, stage: str) -> ModelSelection | None:
        """The exact-stage choice, or the existing broad critic choice."""
        return self.stages.get(stage) or (
            self.review_model if stage in workflow_rules.CRITIC_STAGES else None
        )


def runners_of(state: dict[str, Any]) -> Runners:
    """The feature's override, or the empty one; a malformed key is refused."""
    override = state.get("runners")
    if not override:
        return Runners()
    problems = runners_problems(override)
    if problems:
        raise StateError(
            "the workspace `runners` override is malformed: " + "; ".join(problems),
            "repair it with `./adlc runners <slug> …` and run `./adlc validate`",
        )
    return Runners(
        build=str(override.get("build") or ""),
        review=tuple(str(tool) for tool in override.get("review") or ()),
        # An entry without a source is the operator's: no other source existed
        # when the records without the key were written.
        specification=_model_selection(
            override.get("specification"), source="operator"
        ),
        plan=_model_selection(override.get("plan")),
        light=_model_selection(override.get("light")),
        review_model=_model_selection(override.get("review_model")),
        stages={
            stage: ModelSelection(**selection)
            for stage, selection in (override.get("stages") or {}).items()
        },
        excluded=tuple(override.get("excluded") or ()),
        coordinator=_model_selection(override.get("coordinator")),
    )


def _model_selection(
    value: dict[str, str] | None, **unstated: str
) -> ModelSelection | None:
    return ModelSelection(**{**unstated, **value}) if value is not None else None


def effective_build(table: Policy, runners: Runners) -> str:
    """The saved eligible build, else the first remaining policy entry."""
    if (
        runners.build in table.author_harnesses
        and runners.build not in runners.excluded
    ):
        return runners.build
    eligible = [tool for tool in table.build_harness if tool not in runners.excluded]
    if not eligible:
        return ""
    return eligible[0]


def resolve_model_selection(
    table: Policy,
    *,
    model: str | None,
    effort: str | None,
    stage_class: str,
    complexity: str,
    existing: ModelSelection | None = None,
    tie_harnesses: tuple[str, ...] = (),
    harness: str | None = None,
) -> ModelSelection:
    """Resolve the longest family across harnesses and validate its effort.

    Harnesses that tie at the longest family yield to the one of them in
    `tie_harnesses`; without one the tie is refused. The specification passes
    the build harnesses: a hand-run harness lists the strongest Claude and
    Codex families too, and a refused tie left the operator no way to name
    those two models for a specification.
    """
    effort_only = model is None
    requested_harness = harness
    if model is None:
        if existing is None:
            raise StateError(
                "an effort alone needs an existing model override",
                "pass a model with the effort",
            )
        if requested_harness is not None and requested_harness != existing.tool:
            raise StateError(
                "an effort-only update retains the existing harness",
                "pass a model to select another harness",
            )
        harness = table.harness(existing.tool)
        model = existing.model
    else:
        model = normalize_model(model)
        matches = [
            (len(family.family), harness)
            for harness in table.harnesses.values()
            if requested_harness is None or harness.tool == requested_harness
            if (family := harness.family_of(model)) is not None
            if requested_harness is not None
            or not (harness.tool == "antigravity" and family.provider == "anthropic")
        ]
        longest = max((length for length, _ in matches), default=0)
        winners = [harness for length, harness in matches if length == longest]
        if len(winners) > 1:
            winners = [h for h in winners if h.tool in tie_harnesses]
        if len(winners) != 1:
            raise StateError(
                f"model {model!r} has an unknown or ambiguous policy harness",
                "choose a model with one longest matching policy family",
            )
        harness = winners[0]
    if harness is None:
        raise StateError(
            "the model override's harness is absent from the policy",
            "choose a current policy model",
        )
    candidate = harness.candidate(
        "review" if stage_class == "specification" else stage_class, complexity
    )
    family = harness.family_of(model)
    default_effort = candidate.effort if candidate else ""
    if stage_class in ("review", "spec-review", "plan-review"):
        default_effort = family.default_effort if family else ""
    elif stage_class == "specification":
        default_effort = harness.specification_default_effort or default_effort
    selected_effort = (
        effort
        if effort is not None
        else (existing.effort if effort_only and existing else default_effort)
    )
    if effort is None and family and not harness.supports(model, selected_effort):
        selected_effort = family.default_effort or selected_effort
    if not execution.MODEL_TOKEN.fullmatch(model) or not harness.supports(
        model, selected_effort
    ):
        raise StateError(
            f"model {model!r} or effort {selected_effort!r} is invalid for {harness.tool}",
            f"pass an explicit supported effort from {family.efforts if family and family.efforts else harness.efforts}",
        )
    return ModelSelection(harness.tool, model, selected_effort)


def _tool_list_problems(
    name: str, value: Any, known: Iterable[str], *, nonempty: bool = False
) -> list[str]:
    if not isinstance(value, list) or (nonempty and not value):
        return [f"{name} must be a {'non-empty ' if nonempty else ''}list"]
    problems = [
        f"{name} entry {item!r} is not one of {list(known)}"
        for item in value
        if not isinstance(item, str) or item not in known
    ]
    if (
        len({item for item in value if isinstance(item, str)}) != len(value)
        and not problems
    ):
        problems.append(f"{name} lists a harness twice")
    return problems


def runners_problems(override: Any) -> list[str]:
    """Every way the `runners` key can be wrong, each named by its field.

    Checked against the recorded tool vocabulary and not the policy file, so
    the record validator stays a reader of the record alone; the command that
    writes the key also checks that the policy knows the harness.
    """
    if override is None or override == {}:
        return []
    if not isinstance(override, dict):
        return ["runners is not a map"]
    problems: list[str] = []
    for key in sorted(
        set(override)
        - {
            "build",
            "review",
            "specification",
            "plan",
            "light",
            "review_model",
            "stages",
            "excluded",
            "coordinator",
        }
    ):
        problems.append(f"runners.{key} is not a runners key")
    build = override.get("build")
    if build is not None and (
        not isinstance(build, str) or build not in execution.TOOLS
    ):
        problems.append(f"runners.build {build!r} is not one of {execution.TOOLS}")
    review = override.get("review")
    if review is not None:
        if not isinstance(review, list) or not review:
            problems.append("runners.review must be a non-empty list")
        else:
            for item in review:
                if not isinstance(item, str) or item not in execution.TOOLS:
                    problems.append(
                        f"runners.review entry {item!r} is not one of {execution.TOOLS}"
                    )
            if all(isinstance(item, str) for item in review) and len(
                set(review)
            ) != len(review):
                problems.append("runners.review lists a harness twice")
    if "excluded" in override:
        problems += _tool_list_problems(
            "runners.excluded", override["excluded"], execution.TOOLS
        )
    required = {"tool", "model", "effort"}
    selections = [
        (name, override[name], optional)
        for name, optional in (
            ("specification", {"need", "source"}),
            ("plan", set()),
            ("light", set()),
            ("review_model", set()),
            ("coordinator", set()),
        )
        if name in override
    ]
    stages = override.get("stages", {})
    if not isinstance(stages, dict):
        problems.append("runners.stages must be a map")
    else:
        for stage, selection in stages.items():
            if stage not in workflow_rules.STAGE_IDS:
                problems.append(f"runners.stages.{stage} is not an executable stage")
            selections.append((f"stages.{stage}", selection, set()))
    for name, selection, optional in selections:
        if (
            not isinstance(selection, dict)
            or not required <= set(selection)
            or set(selection) - required - optional
        ):
            problems.append(
                f"runners.{name} must state tool, model, and effort"
                + (", and no key other than need and source" if optional else "")
            )
            continue
        if selection["tool"] not in execution.TOOLS:
            problems.append(f"runners.{name}.tool is not a recorded harness")
        for key in ("model", "effort"):
            if not isinstance(
                selection[key], str
            ) or not execution.MODEL_TOKEN.fullmatch(selection[key]):
                problems.append(f"runners.{name}.{key} must be a model token")
        if optional:
            problems += _need_and_source_problems(selection)
    return problems


def _need_and_source_problems(selection: dict[str, Any]) -> list[str]:
    """A need exists exactly for a judged or fallback selection.

    The operator states a model and no need, so a need beside the operator
    source, or a judged selection without one, is a record no command writes;
    a usage-limit replacement would then select from a need nobody assessed.
    """
    at = "runners.specification"
    source = selection.get("source", "operator")
    if source not in SPECIFICATION_SOURCES:
        return [f"{at}.source is not one of {list(SPECIFICATION_SOURCES)}"]
    problems: list[str] = []
    if "need" in selection and selection["need"] not in SPECIFICATION_NEEDS:
        problems.append(f"{at}.need is not one of {list(SPECIFICATION_NEEDS)}")
    if ("need" in selection) != (source != "operator"):
        problems.append(
            f"{at} states a need exactly when its source is assessment or fallback"
        )
    return problems


# --- the per-feature complexity ---------------------------------------------------


def complexity_of(state: dict[str, Any]) -> str:
    """The feature's declared complexity; absent or empty reads as `complex`.

    `complex` is the column that holds the candidates every record was run
    and audited against before the key existed, so an archived record keeps
    its meaning and its audit verdicts. A malformed value is refused rather
    than read as a default, because a silent fallback would select another
    model with nothing in the output to say why.
    """
    value = state.get("complexity")
    if not value:
        return UNSTATED_COMPLEXITY
    if value not in COMPLEXITY_ORDER:
        raise StateError(
            f"the workspace `complexity` {value!r} is not one of {COMPLEXITY_ORDER}",
            "correct it with `./adlc complexity <slug> <value>` and run "
            "`./adlc validate`",
        )
    return str(value)
