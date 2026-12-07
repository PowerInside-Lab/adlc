"""Model eligibility and stage selection from supplied policy and record data."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from shutil import which
from typing import Any

from adlc import documents, policy, stops, workflow_rules
from adlc.state import StateError

STAGE_CLASSES: dict[str, str] = {
    "specification": "review",
    "close": "light",
    "implement": "build",
    "plan": "plan",
    **{stage: "review" for stage in sorted(workflow_rules.CRITIC_STAGES)},
    "spec-review": "spec-review",
    "plan-review": "plan-review",
    "plan-security-review": "plan-review",
    # A new worker on the code author's harness prepares the operator's trial
    # and records the answer: structured work, not a rewrite of the code.
    workflow_rules.ACCEPT: "light",
}


@dataclass(frozen=True)
class Verdict:
    """The model-and-provider reading of one run."""

    stage_class: str
    meets_class: bool
    same_provider_as_producer: bool
    classifiable: bool
    producers: tuple[str, ...]
    candidates: tuple[str, ...]
    #: The provider the policy attributes to the run's model under its harness;
    #: `unknown` when no family covers the model.
    provider: str = policy.UNKNOWN
    #: The feature complexity whose cell the run is read against.
    complexity: str = policy.UNSTATED_COMPLEXITY
    #: The specification selection the run is read against, in place of a cell.
    label: str = ""

    @property
    def cell(self) -> str:
        return self.label or cell_name(self.stage_class, self.complexity)

    @property
    def matches_policy(self) -> bool:
        return (
            self.classifiable
            and self.meets_class
            and not self.same_provider_as_producer
        )

    @property
    def proved_mismatch(self) -> bool:
        """A mismatch the policy calls proved, and therefore actionable.

        A classifiable model below the class, or a review on the producer's
        provider. An unavailable or unlisted identity is neither: it is
        recorded and run, never asked about, so nothing is gained by reading
        the candidates.
        """
        return (
            self.classifiable and not self.meets_class
        ) or self.same_provider_as_producer


def verdict_of(
    table: policy.Policy,
    state: dict[str, Any],
    stage: str,
    *,
    tool: str,
    model: str,
    effort: str,
    provider: str = "",
    phases: tuple[str, ...] = (),
    target: str = "",
    review_text: Mapping[str, str] | None = None,
    as_of: workflow_rules.AsOf | None = None,
) -> Verdict:
    """One run's identity against a loaded policy.

    Split from `evaluate` so the KPI can read every recorded run against the
    policy it loaded once, rather than reading the file per entry.

    The provider is the one the policy attributes to the model under its harness;
    the recorded `provider` is the fallback for a run whose model no family
    covers, so an old record still names who reviewed whom.

    A `resolve` is read at the class `resolve_class` gives its target reviews,
    from `review_text`; a report the caller did not supply keeps the author's
    class.

    A run on the selected harness of a specification selection is read against
    that selection and never against a review cell. A run on another harness
    is read against that harness's candidate of the selected need, when the
    selection states a need and the harness states the candidate: a
    specification that ran before a usage limit excluded its harness keeps the
    verdict of the need it ran at.
    """
    complexity = policy.complexity_of(state)
    if stage == "resolve":
        stage_class = resolve_class(
            state, _paths(target), review_text or {}, as_of=as_of
        )
    else:
        stage_class = STAGE_CLASSES.get(stage, "")
    attributed = table.provider_of(tool, model)
    effective_provider = (
        attributed if attributed != policy.UNKNOWN else provider.strip().lower()
    )
    producers = producer_providers(state, stage, phases, target)
    harness = table.harness(tool)
    cells = {
        name: cell
        for name, other in table.harnesses.items()
        if (cell := other.candidate(stage_class, complexity)) is not None
    }
    selected = select_stage(
        table,
        state,
        stage,
        phases=phases,
        target=target,
        reviews=_paths(target),
        review_text=review_text,
        as_of=as_of,
    )
    label = ""
    if selected is not None:
        chosen = policy.Candidate(selected.model, selected.effort)
        if selected.source:
            need = selected.need or table.specification_fallback
            needed = {
                name: cell
                for name, other in table.harnesses.items()
                if (cell := other.specification.get(need)) is not None
            }
            if tool == selected.tool or (selected.need and tool in needed):
                cells, label = {**needed, selected.tool: chosen}, selected.label
        if selected.tool in cells or stage_class == "plan" or selected.label:
            cells[selected.tool] = chosen
            if tool == selected.tool and (stage_class == "plan" or selected.label):
                label = selected.cell
    wanted = cells.get(tool)
    explicit_critic = policy.runners_of(state).stage_selection(stage)
    if (
        stage in workflow_rules.CRITIC_STAGES
        and explicit_critic
        and tool == explicit_critic.tool
    ):
        cells[tool] = policy.Candidate(explicit_critic.model, explicit_critic.effort)
        # Advice names the selected pair; compliance keeps the stage default.
        # A saved weaker pair must not lower its own audit requirement.
        default = (
            harness.candidate(stage_class, complexity)
            if harness is not None and harness.candidates
            else None
        )
        wanted = (
            default
            if default
            and table.provider_of(tool, default.model)
            == table.provider_of(tool, explicit_critic.model)
            != policy.UNKNOWN
            else cells[tool]
        )
        label = f"{stage_class} × operator"
    candidates = tuple(
        f"{name}: {cell.model}, effort {cell.effort}"
        for name, cell in sorted(cells.items())
    )
    if not stage_class or harness is None or wanted is None:
        return Verdict(
            stage_class=stage_class,
            meets_class=False,
            same_provider_as_producer=bool(effective_provider)
            and effective_provider in producers,
            classifiable=False,
            producers=producers,
            candidates=candidates,
            provider=effective_provider or policy.UNKNOWN,
            complexity=complexity,
            label=label,
        )
    model_rank = harness.model_rank(model)
    effort_rank = harness.effort_rank(effort)
    classifiable = (
        (model_rank >= 0 or not harness.candidates)
        and effort_rank >= 0
        and harness.supports(model, effort)
    )
    return Verdict(
        stage_class=stage_class,
        meets_class=classifiable
        and effective_provider == table.provider_of(tool, wanted.model)
        and effective_provider != policy.UNKNOWN
        and (
            explicit_critic is None
            or stage not in workflow_rules.CRITIC_STAGES
            or effective_provider
            == table.provider_of(explicit_critic.tool, explicit_critic.model)
        )
        and (
            (model == wanted.model and effort == wanted.effort)
            if not harness.candidates
            else model_rank >= harness.model_rank(wanted.model)
            and effort_rank >= harness.effort_rank(wanted.effort)
        ),
        same_provider_as_producer=bool(effective_provider)
        and effective_provider in producers,
        classifiable=classifiable,
        producers=producers,
        candidates=candidates,
        provider=effective_provider or policy.UNKNOWN,
        complexity=complexity,
        label=label,
    )


def producer_providers(
    state: dict[str, Any],
    stage: str,
    phases: tuple[str, ...] = (),
    target: str = "",
) -> tuple[str, ...]:
    """The providers that produced the object this stage reviews.

    A review on the producer's own provider shares its blind spots, so the
    reviewer needs to know who wrote the thing. A stage that reviews nothing has
    no producer; a producer the record does not identify is `unknown`.
    """
    if stage not in workflow_rules.CRITIC_STAGES:
        return ()
    found = {
        provider for _tool, provider in producer_runs(state, stage, phases, target)
    }
    return tuple(sorted(found)) or (policy.UNKNOWN,)


def producer_runs(
    state: dict[str, Any],
    stage: str,
    phases: tuple[str, ...] = (),
    target: str = "",
) -> tuple[tuple[str, str], ...]:
    """`(tool, provider)` of every completed run that produced the reviewed object.

    `spec-review` names the latest completed scope author only when the reviewed
    object is this feature's own specification: an external document the
    feature did not write has no recorded author, even when the feature has a
    scope history. Plan reviews count the plan's writer and every resolve pass
    that amended it; code reviews count the implementations of the target
    phases and the code-changing resolve passes under their reviews.
    """
    history = [e for e in state.get("history") or [] if isinstance(e, dict)]
    if stage == "spec-review":
        if not _reviews_own_specification(state, target):
            return ()
        scopes = [e for e in history if e.get("stage") == "specification"]
        return (_run_identity(scopes[-1]),) if scopes else ()
    if stage in ("plan-review", "plan-security-review"):
        found = _runs_of(history, "plan")
        found |= _pass_runs(history, "plan-review")
        if stage == "plan-security-review":
            found |= _pass_runs(history, "plan-security-review")
        return tuple(sorted(found))
    if stage in ("code-review", "code-security-review"):
        found = _runs_of(history, "implement", phases)
        found |= _pass_runs(history, "code-review", phases)
        if stage == "code-security-review":
            found |= _pass_runs(history, "code-security-review", phases)
        return tuple(sorted(found))
    return ()


def _reviews_own_specification(state: dict[str, Any], target: str) -> bool:
    """Whether a specification review reads the feature's own spec.

    The derived target is the declared external specification when one exists,
    else the feature specification; an explicit path is compared with the
    declared feature specification.
    """
    declared = state.get("documents") or {}
    own = str(declared.get("feature_spec") or "")
    external = str(declared.get("spec") or "")
    if target and _looks_like_path(target):
        return bool(own) and target == own
    return not external


def _run_identity(entry: dict[str, Any]) -> tuple[str, str]:
    provider = str(entry.get("provider") or "").strip().lower() or policy.UNKNOWN
    return (str(entry.get("tool") or ""), provider)


def _runs_of(
    history: list[dict[str, Any]], stage: str, phases: tuple[str, ...] = ()
) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for entry in history:
        if entry.get("stage") != stage:
            continue
        covered = {str(p) for p in entry.get("phases") or []}
        if phases and not covered & set(phases):
            continue
        found.add(_run_identity(entry))
    return found


def _pass_runs(
    history: list[dict[str, Any]], stage: str, phases: tuple[str, ...] = ()
) -> set[tuple[str, str]]:
    """A resolve pass that amended the reviewed object is a producer of it too."""
    found: set[tuple[str, str]] = set()
    for entry in history:
        if entry.get("stage") != stage:
            continue
        covered = {str(p) for p in entry.get("phases") or []}
        if phases and covered and not covered & set(phases):
            continue
        for result in entry.get("resolution") or []:
            if isinstance(result, dict) and result.get("outcome") != "record":
                found.add(_run_identity(result))
    return found


def cell_name(stage_class: str, complexity: str) -> str:
    """How a (class × complexity) cell is named wherever it is printed.

    Model and effort do not identify a cell: one pair fills several cells of
    the table, so every reader that reports a selection names the cell itself.
    """
    return f"{stage_class} × {complexity}"


def specification_label(need: str, source: str) -> str:
    """How a specification selection is named wherever it is printed.

    The selection is no (class × complexity) cell: the need is assessed before
    the feature complexity exists, and an operator's model states no need. The
    first word and the separator stay those of a cell, so a reader that splits
    a saved label at the separator still reads one word.
    """
    chosen = f"{need} ({source})" if need else source
    return f"{stops.SPECIFICATION} × {chosen}"


@dataclass(frozen=True)
class Selection:
    """The harness, model, and effort the policy recommends for one stage."""

    stage: str
    stage_class: str
    tool: str
    model: str
    effort: str
    independent: bool = True
    reason: str = ""
    complexity: str = policy.UNSTATED_COMPLEXITY
    excluded: tuple[str, ...] = ()
    #: A specification selection's need and source. An explicit plan selection
    #: also has a label in place of the complexity cell.
    need: str = ""
    source: str = ""
    label: str = ""

    @property
    def cell(self) -> str:
        return self.label or cell_name(self.stage_class, self.complexity)

    def line(self) -> str:
        text = (
            f"Recommended: {self.tool} {self.model} effort {self.effort} ({self.cell})"
        )
        if not self.independent:
            text += f"; independent: no — {self.reason}"
        elif self.reason:
            text += f"; {self.reason}"
        if self.excluded:
            text += f"; excluded: {', '.join(self.excluded)}"
        return text


def select_stage(
    table: policy.Policy,
    state: dict[str, Any],
    stage: str,
    *,
    phases: tuple[str, ...] = (),
    target: str = "",
    reviews: tuple[str, ...] = (),
    review_text: Mapping[str, str] | None = None,
    as_of: workflow_rules.AsOf | None = None,
) -> Selection | None:
    """One shared selector for the brief, the completion advice, and the driver.

    A review takes the eligible reviewer the feature has used least; `build`
    and `light` take the build harness; `resolve` is the author's return, so it
    takes the one producer's harness at the class `resolve_class` gives the
    covered reviews — the author's class, or `light` for a decision-only pass —
    and the build harness with a recorded reason when the producer is unknown
    or more than one. `review_text` holds the covered review reports the
    caller read; without it a resolve keeps the author's class. The
    specification, and a writing resolve of its reviews under a saved
    selection, take the specification selection (`_specification`).
    """
    if not stage:
        return None
    runners = policy.runners_of(state)
    build = policy.effective_build(table, runners)
    if not build:
        return None
    if stage in workflow_rules.CRITIC_STAGES:
        return _select_reviewer(table, state, stage, phases, target, runners)
    if stage in runners.stages:
        return _at(table, state, stage, STAGE_CLASSES.get(stage, "build"), build)
    if stage == workflow_rules.ACCEPT:
        # The operator reviews; a light worker prepares it, on the harness of
        # the code's author.
        history = [e for e in state.get("history") or [] if isinstance(e, dict)]
        authors = {tool for tool, _provider in _runs_of(history, "implement")}
        tool = next(iter(authors)) if len(authors) == 1 else ""
        return _at(
            table,
            state,
            stage,
            STAGE_CLASSES[stage],
            tool or build,
        )
    if stage == "resolve":
        review_stages = _review_stages_of(state, reviews)
        tools = {
            tool
            for review_stage in review_stages
            for tool, _provider in producer_runs(state, review_stage)
            if tool in table.harnesses
        }
        author_class = resolve_class(state, reviews, review_text or {}, as_of=as_of)
        specification = stops.SPECIFICATION in {
            stops.flow().authors.get(stops.flow().object_of(review_stage), "")
            for review_stage in review_stages
        }
        # Without a saved selection the pass keeps the producer's harness at
        # the author's class: a specification finished before the selection
        # existed keeps the model of its resolve.
        if author_class != "light" and specification and runners.specification:
            return _specification(table, state, stage, author_class, runners, build)
        if len(tools) == 1:
            return _at(table, state, stage, author_class, next(iter(tools)))
        reason = "no producer harness is recorded" if not tools else "several producers"
        return _at(
            table, state, stage, author_class, build, independent=True, reason=reason
        )
    if stage == stops.SPECIFICATION:
        return _specification(table, state, stage, STAGE_CLASSES[stage], runners, build)
    return _at(table, state, stage, STAGE_CLASSES.get(stage, "build"), build)


def _specification(
    table: policy.Policy,
    state: dict[str, Any],
    stage: str,
    stage_class: str,
    runners: policy.Runners,
    build: str,
) -> Selection | None:
    """The specification author's model, by need and never by a review cell.

    A saved selection on an eligible harness is used as saved. One on an
    excluded harness yields to the effective build at the candidate of its
    need, so a usage limit does not move a judged specification to another
    need; an operator's model exists on no other harness and states no need,
    so it yields to the fallback need, as a missing selection does.
    """
    saved = runners.specification
    reason = ""
    if saved is None or saved.tool in runners.excluded:
        need = (saved.need if saved else "") or table.specification_fallback
        candidate = table.specification_candidate(build, need)
        if candidate is None:
            raise StateError(
                f"harness {build!r} has no {need} specification candidate in "
                "the policy",
                "repair references/model-policy.yml or the feature's runners override",
            )
        if saved is not None:
            reason = "the author's harness is excluded after a usage limit"
        saved = policy.ModelSelection(
            build,
            candidate.model,
            candidate.effort,
            need,
            saved.source if saved and saved.need else "fallback",
        )
    chosen = _at(
        table, state, stage, stage_class, saved.tool, reason=reason, override=saved
    )
    if chosen is None:
        return None
    return replace(
        chosen,
        need=saved.need,
        source=saved.source,
        label=specification_label(saved.need, saved.source),
    )


def selection_at(
    table: policy.Policy,
    state: dict[str, Any],
    stage: str,
    stage_class: str,
    tool: str,
) -> Selection | None:
    """The record's current cell of `stage_class` on a harness already chosen:
    an author's own harness when its session is reopened, and the light cell
    of that harness for a launch whose only job is presenting an approval."""
    return _at(table, state, stage, stage_class, tool)


def _author_class(review_stages: list[str]) -> str:
    """The class of the stage that wrote the reviewed object.

    A resolve is the author's return: it rewrites the specification, the plan,
    or the code, so it runs at the class that object was written at, never
    a class the reviews imply.
    """
    lifecycle_flow = stops.flow()
    authors = {
        lifecycle_flow.authors.get(lifecycle_flow.object_of(stage), "")
        for stage in review_stages
    }
    if len(authors) != 1:
        return "build"
    return STAGE_CLASSES.get(authors.pop(), "build")


def resolve_class(
    state: dict[str, Any],
    reviews: tuple[str, ...],
    review_text: Mapping[str, str],
    *,
    as_of: workflow_rules.AsOf | None = None,
) -> str:
    """The class one resolve pass runs at: `light` for a decision-only pass.

    A disposition (`workflow_rules.disposition`) is decision-only: it records the
    operator's decision on each stopped finding and rewrites nothing. `as_of`
    reads the record as it stood before a recorded pass, so that pass
    classifies as it did when it started.

    A pass whose covered reviews propose only to defer or reject records
    decisions and rewrites nothing, so it runs at `light`; one proposed fix
    keeps the author's class, because the pass then rewrites the object. The
    one classifier every reader calls: the brief, the completion advice, the
    driver's launch, the model audit, and the per-run token rows, so a pass is
    classified the same way before it runs and after it is recorded.

    `reviews` names the covered review reports, open or closed, so a recorded
    pass still classifies; () covers every open review. A report missing from
    `review_text`, or one with no finding, keeps the author's class: the rule
    fails toward more capability, never less.
    """
    if workflow_rules.disposition(state, reviews, as_of):
        return "light"
    entries = _review_entries(state, reviews)
    author = _author_class([str(e.get("stage") or "") for e in entries])
    proposals: list[str] = []
    for entry in entries:
        text = review_text.get(str(entry.get("review") or ""))
        if text is None:
            return author
        if entry.get("closure_findings"):
            return author
        proposals += [finding.proposed for finding in documents.read_findings(text)]
    if proposals and all(stops.is_deferred_or_rejected(p) for p in proposals):
        return "light"
    return author


def _review_entries(
    state: dict[str, Any], reviews: tuple[str, ...]
) -> list[dict[str, Any]]:
    """The review entries a resolve covers: the named reports, open or closed,
    or every open review when none is named."""
    if not reviews:
        return workflow_rules.open_reviews(state)
    return [
        e
        for e in state.get("history") or []
        if isinstance(e, dict)
        and e.get("stage") in workflow_rules.REVIEW_STAGES
        and str(e.get("review") or "") in reviews
    ]


def _review_stages_of(state: dict[str, Any], reviews: tuple[str, ...]) -> list[str]:
    return [str(e.get("stage") or "") for e in _review_entries(state, reviews)]


CODE = "code"


def resolve_object(state: dict[str, Any], reviews: tuple[str, ...]) -> str:
    """The one object whose findings a resolve covers; "" for none or two."""
    lifecycle_flow = stops.flow()
    objects = {lifecycle_flow.object_of(s) for s in _review_stages_of(state, reviews)}
    return objects.pop() if len(objects) == 1 else ""


def _paths(target: str) -> tuple[str, ...]:
    """The comma-separated review paths a resolve target names."""
    return tuple(part.strip() for part in target.split(",") if part.strip())


def _reviewer_refusal(
    table: policy.Policy,
    runners: policy.Runners,
    tool: str,
    candidate: policy.Candidate | None,
    producers: set[str],
) -> str:
    """The ordered eligibility checks shared by selection and its hold reason."""
    harness = table.harness(tool)
    if tool not in (runners.review or table.reviewers):
        return f"explicit reviewer {tool} is outside the configured reviewer list"
    if tool in runners.excluded:
        return f"reviewer {tool} is excluded"
    if harness is None or not harness.headless:
        return f"reviewer {tool} has no headless launch"
    if not which(harness.command):
        return f"reviewer executable {harness.command} is unavailable on PATH"
    if candidate is None or not harness.supports(candidate.model, candidate.effort):
        return f"reviewer {tool} has no supported model/effort pair"
    provider = table.provider_of(tool, candidate.model)
    if provider == policy.UNKNOWN:
        return f"reviewer {tool} model provider is unknown"
    if provider in producers:
        return f"reviewer {tool} shares a producer's provider ({provider})"
    return ""


def _select_reviewer(
    table: policy.Policy,
    state: dict[str, Any],
    stage: str,
    phases: tuple[str, ...],
    target: str,
    runners: policy.Runners,
) -> Selection | None:
    configured = runners.review or table.reviewers
    if not any(table.harness(tool) is not None for tool in configured):
        raise StateError(
            "no configured reviewer is a harness in the policy",
            "choose a current reviewer harness",
        )
    complexity = policy.complexity_of(state)
    stage_class = STAGE_CLASSES[stage]
    runs = producer_runs(state, stage, phases, target)
    producers = {p for _t, p in runs if p != policy.UNKNOWN}
    unproved = not runs or any(p == policy.UNKNOWN for _t, p in runs)

    if selected := runners.stage_selection(stage):
        candidate = policy.Candidate(selected.model, selected.effort)
        reason = _reviewer_refusal(table, runners, selected.tool, candidate, producers)
        if reason:
            return None
        return _at(
            table,
            state,
            stage,
            stage_class,
            selected.tool,
            override=selected,
            independent=not unproved,
            reason=(
                "a producer is unknown, so independence is unproved" if unproved else ""
            ),
        )
    eligible = [
        tool
        for tool in configured
        if not _reviewer_refusal(
            table,
            runners,
            tool,
            table.candidate(tool, stage_class, complexity),
            producers,
        )
    ]
    history = [e for e in state.get("history") or [] if isinstance(e, dict)]
    used = {
        tool: sum(
            1
            for e in history
            if e.get("stage") in workflow_rules.CRITIC_STAGES
            and e.get("tool") == tool
            and e.get("verdict") not in (None, "failed", "error")
        )
        for tool in eligible
    }
    if not eligible:
        return None
    chosen = min(eligible, key=lambda tool: (used[tool], configured.index(tool)))
    return _at(
        table,
        state,
        stage,
        stage_class,
        chosen,
        independent=not unproved,
        reason="a producer is unknown, so independence is unproved" if unproved else "",
    )


def selection_hold_reason(
    table: policy.Policy,
    state: dict[str, Any],
    stage: str = "",
    *,
    phases: tuple[str, ...] = (),
    target: str = "",
) -> str:
    if not policy.effective_build(table, policy.runners_of(state)):
        return "usage-limit: every build harness is excluded"
    runners = policy.runners_of(state)
    if not stage:
        following = workflow_rules.derive_next_stage(state)
        stage, phases = following.stage, following.phases
    selected = runners.stage_selection(stage)
    if selected and stage in workflow_rules.CRITIC_STAGES:
        reason = _reviewer_refusal(
            table,
            runners,
            selected.tool,
            policy.Candidate(selected.model, selected.effort),
            set(producer_providers(state, stage, phases, target)),
        )
        if reason:
            return reason
    return "every eligible reviewer is excluded, unavailable, lacks headless support, or shares a producer's provider"


def _at(
    table: policy.Policy,
    state: dict[str, Any],
    stage: str,
    stage_class: str,
    tool: str,
    *,
    independent: bool = True,
    reason: str = "",
    override: policy.ModelSelection | None = None,
) -> Selection | None:
    """The candidate of the record's (class × complexity) cell on `tool`."""
    complexity = policy.complexity_of(state)
    runners = policy.runners_of(state)
    build = policy.effective_build(table, runners)
    if not build:
        return None
    if override is None and stage_class == "light" and runners.light:
        override = runners.light
    if override is None and stage_class == "plan" and runners.plan:
        override = runners.plan
    override = runners.stages.get(stage) or override
    if override:
        tool = override.tool
    if tool in runners.excluded:
        tool = build
        override = None
        reason = "the author's harness is excluded after a usage limit"
    candidate = table.candidate(tool, stage_class, complexity)
    if override:
        harness = table.harness(tool)
        if (
            harness is None
            or harness.family_of(override.model) is None
            or not harness.supports(override.model, override.effort)
        ):
            raise StateError(
                "the explicit model selection does not match its policy harness or effort scale",
                "correct the runners model override",
            )
        candidate = policy.Candidate(override.model, override.effort)
    if candidate is None:
        raise StateError(
            f"harness {tool!r} has no {cell_name(stage_class, complexity)} "
            "candidate in the policy",
            "repair references/model-policy.yml or the feature's runners override",
        )
    return Selection(
        stage=stage,
        stage_class=stage_class,
        tool=tool,
        model=candidate.model,
        effort=candidate.effort,
        independent=independent,
        reason=reason,
        complexity=complexity,
        excluded=runners.excluded,
        label=(
            f"{'specification' if stage == stops.SPECIFICATION else stage_class} × operator"
            if override
            and (
                stage in runners.stages
                or stage_class in ("plan", "review", "spec-review", "plan-review")
            )
            else ""
        ),
    )


def _looks_like_path(value: str) -> bool:
    return "/" in value or value.endswith((".md", ".yml", ".yaml"))
