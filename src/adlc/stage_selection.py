"""Model eligibility and stage selection from supplied policy and record data."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from shutil import which
from typing import Any

from adlc import documents, execution, policy, quota, stops, workflow_rules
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
    #: True when a critic stage has no producer or an unbounded unknown producer.
    producer_unproved: bool = False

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
    extra_producers: tuple[tuple[str, str], ...] = (),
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
    runs = producer_runs(
        state,
        stage,
        phases,
        target,
        extra_producers=extra_producers,
        table=table,
    )
    producers = tuple(sorted({p for _tool, p in runs})) or (
        (policy.UNKNOWN,) if stage in workflow_rules.CRITIC_STAGES else ()
    )
    unproved = stage in workflow_rules.CRITIC_STAGES and _has_unbounded_producer(
        table, runs
    )
    overlaps = _shares_producer(table, tool, model, effective_provider, runs)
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
        extra_producers=extra_producers,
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
    if harness is not None and wanted is not None:
        # A run on the quota route's provider is read against the route: a
        # Lead that wrote the specification on Opus 5.5 implements on it.
        route = harness.route(wanted)
        if route and table.provider_of(tool, model) == table.provider_of(
            tool, route.model
        ):
            wanted = route
    candidates = tuple(
        f"{name}: {cell.model}, effort {cell.effort}"
        for name, cell in sorted(cells.items())
    )
    if not stage_class or harness is None or wanted is None:
        return Verdict(
            stage_class=stage_class,
            meets_class=False,
            same_provider_as_producer=overlaps,
            classifiable=False,
            producers=producers,
            candidates=candidates,
            provider=effective_provider or policy.UNKNOWN,
            complexity=complexity,
            label=label,
            producer_unproved=unproved,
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
        same_provider_as_producer=overlaps,
        classifiable=classifiable,
        producers=producers,
        candidates=candidates,
        provider=effective_provider or policy.UNKNOWN,
        complexity=complexity,
        label=label,
        producer_unproved=unproved,
    )


def producer_providers(
    state: dict[str, Any],
    stage: str,
    phases: tuple[str, ...] = (),
    target: str = "",
    *,
    extra_producers: tuple[tuple[str, str], ...] = (),
    table: policy.Policy | None = None,
) -> tuple[str, ...]:
    """The providers that produced the object this stage reviews.

    A review on the producer's own provider shares its blind spots, so the
    reviewer needs to know who wrote the thing. A stage that reviews nothing has
    no producer; a producer the record does not identify is `unknown`.
    """
    if stage not in workflow_rules.CRITIC_STAGES:
        return ()
    found = {
        provider
        for _tool, provider in producer_runs(
            state,
            stage,
            phases,
            target,
            extra_producers=extra_producers,
            table=table,
        )
    }
    return tuple(sorted(found)) or (policy.UNKNOWN,)


def tool_provider(table: policy.Policy, tool: str, model: str = "") -> str:
    """Resolve `tool` (and optional `model`) to its policy provider, or `unknown`.

    When `model` names a policy family under `tool`, that family decides the
    provider. Otherwise only a single-provider harness resolves by tool name
    alone; a multi-provider harness without a known model returns `unknown`
    instead of guessing from a default cell.
    """
    providers = _possible_providers(table, tool, model)
    return next(iter(providers)) if len(providers) == 1 else policy.UNKNOWN


def _possible_providers(table: policy.Policy, tool: str, model: str = "") -> set[str]:
    attributed = table.provider_of(tool, model)
    if attributed != policy.UNKNOWN:
        return {attributed}
    harness = table.harness(tool)
    if harness is None:
        return set()
    return {family.provider for family in harness.models if family.provider}


def _has_unbounded_producer(
    table: policy.Policy, runs: tuple[tuple[str, str], ...]
) -> bool:
    """Whether `runs` lacks a producer or includes one with no policy provider set."""
    return not runs or any(
        provider == policy.UNKNOWN and not _possible_providers(table, tool)
        for tool, provider in runs
    )


def _shares_producer(
    table: policy.Policy,
    tool: str,
    model: str,
    provider: str,
    runs: tuple[tuple[str, str], ...],
) -> bool:
    candidates = (
        {provider}
        if provider not in ("", policy.UNKNOWN)
        else _possible_providers(table, tool, model)
    )
    return any(
        producer in candidates or (producer == policy.UNKNOWN and author == tool)
        for author, producer in runs
    )


def producer_runs(
    state: dict[str, Any],
    stage: str,
    phases: tuple[str, ...] = (),
    target: str = "",
    *,
    extra_producers: tuple[tuple[str, str], ...] = (),
    table: policy.Policy | None = None,
) -> tuple[tuple[str, str], ...]:
    """`(tool, provider)` of every completed run that produced the reviewed object.

    `spec-review` names the latest completed scope author only when the reviewed
    object is this feature's own specification: an external document the
    feature did not write has no recorded author, even when the feature has a
    scope history. Plan reviews count the plan's writer and every resolve pass
    that amended it; code reviews count the implementations of the target
    phases, post-acceptance repair runs, code-changing resolve passes under
    their reviews, and on a closed feature the terminal `close` entry plus any
    recorded post-close delivery-repair producers.
    """
    history = [e for e in state.get("history") or [] if isinstance(e, dict)]
    if stage not in workflow_rules.CRITIC_STAGES:
        return ()
    from adlc import lifecycle

    policy_table = table or policy.load(Path("."))
    floor = lifecycle.respecify_floor(state)
    found: set[tuple[str, str]] = set()
    if stage == "spec-review":
        if not _reviews_own_specification(state, target):
            return ()
        scopes = [e for e in history if e.get("stage") == "specification"]
        if scopes:
            found.add(_run_identity(scopes[-1], policy_table))
        found |= _pass_runs(history, ("spec-review",), policy_table, floor=floor)
    elif stage in ("plan-review", "plan-security-review"):
        found = _runs_of(history, "plan", table=policy_table)
        found |= _pass_runs(
            history, ("plan-review", "plan-security-review"), policy_table, floor=floor
        )
    elif stage in ("code-review", "code-security-review"):
        found = _runs_of(
            history, "implement", phases, repair_floor=floor, table=policy_table
        )
        found |= _pass_runs(
            history,
            ("code-review", "code-security-review", "accept"),
            policy_table,
            phases,
            floor=floor,
        )
        extra_known_tools = {
            str(extra_tool or "")
            for extra_tool, extra_provider in extra_producers
            if extra_tool
            and str(extra_provider or "").strip().lower() not in ("", policy.UNKNOWN)
        }
        close = execution.close_entry(state)
        if close is not None:
            close_tool, close_provider = _run_identity(close, policy_table)
            if close_provider == policy.UNKNOWN and close_tool:
                close_provider = tool_provider(
                    policy_table, close_tool, str(close.get("model") or "")
                )
            found.add((close_tool, close_provider))
            close_finished = str(close.get("finished") or "")
            for obs in state.get("observations") or []:
                if (
                    isinstance(obs, dict)
                    and obs.get("kind") == "delivery-repair"
                    and str(obs.get("at") or "") >= close_finished
                    and str(obs.get("tool") or "").strip()
                ):
                    obs_tool = str(obs.get("tool") or "").strip()
                    obs_provider = tool_provider(policy_table, obs_tool)
                    if obs_provider != policy.UNKNOWN or obs_tool not in extra_known_tools:
                        found.add((obs_tool, obs_provider))
        for extra_tool, extra_provider in extra_producers:
            if extra_tool or extra_provider:
                found.add(
                    (
                        str(extra_tool or ""),
                        str(extra_provider or "").strip().lower() or policy.UNKNOWN,
                    )
                )
    # Keep the unknown pair as evidence that attribution is unproved. Expand
    lead = state.get("lead") or {}
    author_stage = "specification" if stage == "spec-review" else "plan" if stage.startswith("plan-") else "implement"
    relevant = {entry["seq"] for entry in history if entry.get("seq") is not None and entry.get("stage") == author_stage
                and (not phases or set(entry.get("phases") or []) & set(phases))}
    review_stages = {"spec-review"} if author_stage == "specification" else {"plan-review", "plan-security-review"} if author_stage == "plan" else {"code-review", "code-security-review", "accept"}
    relevant |= {result["seq"] for entry in history if entry.get("stage") in review_stages
                 for result in entry.get("resolution") or [] if result.get("seq") is not None}
    opened = lifecycle.open_run(state)
    if opened and opened.get("seq") is not None and opened.get("stage") == author_stage:
        relevant.add(opened["seq"])
    for session in lead.get("sessions") or []:
        if relevant & set(session.get("run_seqs") or []):
            found.add((session["tool"], tool_provider(policy_table, session["tool"], session.get("model", ""))))
    for child in lead.get("children") or []:
        accepted = child.get("accepted") or child.get("failure") or {}
        if child.get("role") == "delegate" and (child.get("stage") == author_stage or accepted.get("entry_seq") in relevant) and accepted.get("contributed"):
            if not phases or set(phases) & set(child.get("phases") or []):
                producer = accepted["producer"]
                found.add((producer["tool"], tool_provider(policy_table, producer["tool"], producer["model"])))
    # Keep the unknown pair as evidence that attribution is unproved. Expand
    # its possible providers separately so every consumer rejects overlap.
    possible = {
        (tool, provider)
        for tool, unknown in found
        if unknown == policy.UNKNOWN
        for provider in _possible_providers(policy_table, tool)
    }
    return tuple(sorted(found | possible))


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


def _run_identity(entry: dict[str, Any], table: policy.Policy) -> tuple[str, str]:
    tool = str(entry.get("tool") or "")
    attributed = table.provider_of(tool, str(entry.get("model") or ""))
    provider = str(entry.get("provider") or "").strip().lower() or policy.UNKNOWN
    return (tool, attributed if attributed != policy.UNKNOWN else provider)


def _runs_of(
    history: list[dict[str, Any]],
    stage: str,
    phases: tuple[str, ...] = (),
    *,
    table: policy.Policy,
    repair_floor: int | None = None,
) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for entry in history:
        if entry.get("stage") != stage:
            continue
        if entry.get("repair") is True:
            seq = entry.get("seq")
            if repair_floor is None or (type(seq) is int and seq > repair_floor):
                found.add(_run_identity(entry, table))
            continue
        covered = {str(p) for p in entry.get("phases") or []}
        if phases and not covered & set(phases):
            continue
        found.add(_run_identity(entry, table))
    return found


def _pass_runs(
    history: list[dict[str, Any]],
    stages: tuple[str, ...],
    table: policy.Policy,
    phases: tuple[str, ...] = (),
    *,
    floor: int | None = None,
) -> set[tuple[str, str]]:
    """A resolve pass that amended the reviewed object is a producer of it too."""
    from adlc import acceptance

    found: set[tuple[str, str]] = set()
    seen: set[int] = set()
    for entry in history:
        if entry.get("stage") not in stages:
            continue
        covered = {str(p) for p in entry.get("phases") or []}
        if phases and covered and not covered & set(phases):
            continue
        for result in entry.get("resolution") or []:
            if not isinstance(result, dict) or result.get("outcome") in (
                "record",
                "respecify",
            ):
                continue
            seq = result.get("seq")
            if type(seq) is not int or seq <= (floor or 0) or seq in seen:
                continue
            if entry.get("stage") == "accept":
                accepted_tree = (
                    (entry.get("trial") or {}).get("implementation") or {}
                ).get("tree")
                if (
                    isinstance(accepted_tree, str)
                    and acceptance.HASH.fullmatch(accepted_tree)
                    and result.get("tree") == accepted_tree
                ):
                    continue
            seen.add(seq)
            found.add(_run_identity(result, table))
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
    #: The quota line of the candidates this selection judged, when the
    #: caller passed a reading; the driver prints it beside the choice.
    quota: str = ""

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
    extra_producers: tuple[tuple[str, str], ...] = (),
    reading: quota.Reading | None = None,
    operator_build: str = "",
    review_preference: dict[str, str] | None = None,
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

    Only the driver passes `reading`, the quota of its command: a reviewer
    or an automatic author at the cutoff yields (`_select_reviewer`,
    `_move`). Without it the brief, the advice, the timeline, and the audit
    select as before and never start `orca`.
    """
    if not stage:
        return None
    runners = policy.runners_of(state)
    build = policy.effective_build(table, runners)
    if not build:
        return None
    if stage in workflow_rules.CRITIC_STAGES:
        return _select_reviewer(
            table,
            state,
            stage,
            phases,
            target,
            runners,
            extra_producers=extra_producers,
            reading=reading,
            preference=review_preference,
        )
    return _move(
        table,
        state,
        stage,
        _select_author(
            table,
            state,
            stage,
            runners,
            build,
            reviews=reviews,
            review_text=review_text,
            as_of=as_of,
            extra_producers=extra_producers,
        ),
        reading,
        operator_build,
    )


def _select_author(
    table: policy.Policy,
    state: dict[str, Any],
    stage: str,
    runners: policy.Runners,
    build: str,
    *,
    reviews: tuple[str, ...],
    review_text: Mapping[str, str] | None,
    as_of: workflow_rules.AsOf | None,
    extra_producers: tuple[tuple[str, str], ...],
) -> Selection | None:
    """The selection of a stage that is not a critic, before the quota."""
    if stage in runners.stages:
        return _at(table, state, stage, STAGE_CLASSES.get(stage, "build"), build)
    if stage == workflow_rules.ACCEPT:
        # The operator reviews; a light worker prepares it, on the harness of
        # the code's author.
        history = [e for e in state.get("history") or [] if isinstance(e, dict)]
        authors = {
            tool for tool, _provider in _runs_of(history, "implement", table=table)
        }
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
            for tool, _provider in producer_runs(
                state,
                review_stage,
                extra_producers=extra_producers,
                table=table,
            )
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
    *,
    reading: quota.Reading | None = None,
    operator_build: str = "",
) -> Selection | None:
    """The record's current cell of `stage_class` on a harness already chosen:
    an author's own harness when its session is reopened, and the light cell
    of that harness for a launch whose only job is presenting an approval.
    With the driver's `reading`, an automatic harness at the cutoff yields as
    in `select_stage`."""
    return _move(
        table,
        state,
        stage,
        _at(table, state, stage, stage_class, tool),
        reading,
        operator_build,
    )


def is_installed(table: policy.Policy, tool: str) -> bool:
    """Whether `tool` is a policy harness whose executable is on PATH."""
    harness = table.harness(tool)
    return bool(harness and which(harness.command))


def build_pairs(
    table: policy.Policy,
    state: dict[str, Any],
    stage_class: str,
    excluded: tuple[str, ...],
    *,
    need: str = "",
    installed_only: bool = False,
    reading: quota.Reading | None = None,
) -> list[tuple[str, str]]:
    """Each build harness outside `excluded`, in policy order, with its model
    of the record's `stage_class` cell, or of the specification `need`, after
    its quota route under `reading`."""
    return [
        (tool, candidate.model)
        for tool in table.build_harness
        if tool not in excluded
        and (not installed_only or is_installed(table, tool))
        and (
            candidate := _cell_candidate(
                table, state, tool, stage_class, need, reading=reading
            )
        )
    ]


def _cell_candidate(
    table: policy.Policy,
    state: dict[str, Any],
    tool: str,
    stage_class: str,
    need: str,
    *,
    reading: quota.Reading | None = None,
) -> policy.Candidate | None:
    if need:
        candidate = table.specification_candidate(tool, need)
    else:
        candidate = table.candidate(tool, stage_class, policy.complexity_of(state))
    return routed(table, tool, candidate, reading)


def routed(
    table: policy.Policy,
    tool: str,
    candidate: policy.Candidate | None,
    reading: quota.Reading | None,
) -> policy.Candidate | None:
    """`candidate`, or its policy quota route (`Harness.route`) when its
    model's windows are at the cutoff and the route's windows have a reading
    below theirs: a route into a pool without a reading would spend capacity
    nobody saw. Only automatic candidates pass here; an operator's model is
    used as chosen."""
    if candidate is None or reading is None or not reading.at_cutoff(
        tool, candidate.model
    ):
        return candidate
    harness = table.harness(tool)
    route = harness.route(candidate) if harness else None
    if (
        route is None
        or reading.remaining(tool, route.model) is None
        or reading.at_cutoff(tool, route.model)
    ):
        return candidate
    return route


def _route_selection(
    table: policy.Policy, chosen: Selection | None, reading: quota.Reading | None
) -> Selection | None:
    """An automatic selection after its quota route, with the reason."""
    if chosen is None or reading is None:
        return chosen
    route = routed(
        table, chosen.tool, policy.Candidate(chosen.model, chosen.effort), reading
    )
    if route is None or route.model == chosen.model:
        return chosen
    over = reading.at_cutoff(chosen.tool, chosen.model)
    return replace(
        chosen,
        model=route.model,
        effort=route.effort,
        reason="; ".join(
            part
            for part in (chosen.reason, f"{chosen.model} is at the cutoff ({over}); quota route")
            if part
        ),
    )


def most_quota(
    table: policy.Policy,
    state: dict[str, Any],
    stage_class: str,
    reading: quota.Reading,
    excluded: tuple[str, ...],
    *,
    need: str = "",
) -> str:
    """The build harness outside `excluded` with the most remaining quota
    below the cutoff, each judged at its own candidate of the cell (of the
    `need`, for a specification); "" when none remains.

    When one of them has no reading, the first in policy order below the
    cutoff, because a missing reading keeps today's order (`model-policy.md`,
    "Quota"); equal quota also goes to the policy order.
    """
    below = [
        pair
        for pair in build_pairs(
            table,
            state,
            stage_class,
            excluded,
            need=need,
            installed_only=True,
            reading=reading,
        )
        if not reading.at_cutoff(*pair)
    ]
    if not below:
        return ""
    return reading.order(below)[0][0]


def _move(
    table: policy.Policy,
    state: dict[str, Any],
    stage: str,
    chosen: Selection | None,
    reading: quota.Reading | None,
    operator_build: str,
) -> Selection | None:
    """`chosen`, or, when it is automatic and its harness and model are at the
    quota cutoff, the same cell (or need) on the build harness with the most
    quota left; None when none is below the cutoff.

    The move saves no exclusion: a reading is a fact of one command, so the
    harness is a candidate again when its window ends. An operator's choice
    launches also at the cutoff (`_chosen_by_operator`).
    """
    if chosen is None or reading is None:
        return chosen
    runners = policy.runners_of(state)
    pairs = build_pairs(
        table,
        state,
        chosen.stage_class,
        runners.excluded,
        need=chosen.need,
        installed_only=True,
        reading=reading,
    )
    text = reading.text([*pairs, (chosen.tool, chosen.model)])
    over = reading.at_cutoff(chosen.tool, chosen.model)
    installed = is_installed(table, chosen.tool)
    if _chosen_by_operator(runners, stage, chosen, operator_build) or (
        not over and installed
    ):
        return replace(chosen, quota=text)
    tool = most_quota(
        table, state, chosen.stage_class, reading, runners.excluded, need=chosen.need
    )
    candidate = _cell_candidate(
        table, state, tool, chosen.stage_class, chosen.need, reading=reading
    )
    if candidate is None:
        return None
    move_reason = (
        f"{chosen.tool} is at the quota cutoff ({over}); the most quota left"
        if over
        else f"{chosen.tool} executable is unavailable on PATH; the most quota left"
    )
    return replace(
        chosen,
        tool=tool,
        model=candidate.model,
        effort=candidate.effort,
        reason="; ".join(
            part
            for part in (
                chosen.reason,
                move_reason,
            )
            if part
        ),
        quota=text,
    )


def _chosen_by_operator(
    runners: policy.Runners, stage: str, chosen: Selection, operator_build: str
) -> bool:
    """Whether an operator's choice produced `chosen`: its harness is the
    operator's build, or an exact stage choice, an explicit light or plan
    model, or an operator's specification model names it while that harness
    is not excluded (`_at` moves an excluded one to the effective build)."""
    if operator_build and chosen.tool == operator_build:
        return True
    explicit = runners.stages.get(stage) or (
        runners.light
        if chosen.stage_class == "light"
        else runners.plan
        if chosen.stage_class == "plan"
        else None
    )
    if explicit is None and chosen.source == "operator":
        explicit = runners.specification
    return (
        explicit is not None
        and explicit.tool == chosen.tool
        and explicit.tool not in runners.excluded
    )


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
        if text is None and "finding_records" not in entry:
            return author
        if entry.get("closure_findings"):
            return author
        proposals += [finding.proposed for finding in documents.entry_findings(entry, text)]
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
    runs: tuple[tuple[str, str], ...],
    *, lead: bool = False,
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
    if lead:
        return ""
    provider = table.provider_of(tool, candidate.model)
    if provider == policy.UNKNOWN:
        return f"reviewer {tool} model provider is unknown"
    if _shares_producer(table, tool, candidate.model, provider, runs):
        return f"reviewer {tool} shares a producer's provider ({provider})"
    return ""


def _select_reviewer(
    table: policy.Policy,
    state: dict[str, Any],
    stage: str,
    phases: tuple[str, ...],
    target: str,
    runners: policy.Runners,
    *,
    extra_producers: tuple[tuple[str, str], ...] = (),
    reading: quota.Reading | None = None,
    preference: dict[str, str] | None = None,
) -> Selection | None:
    """The explicit critic choice, else the independent reviewer the feature
    used least; with a `reading`, reviewers at the cutoff drop out and, when
    each remaining one has a reading, the most quota left goes first."""
    configured = runners.review or table.reviewers
    if not any(table.harness(tool) is not None for tool in configured):
        raise StateError(
            "no configured reviewer is a harness in the policy",
            "choose a current reviewer harness",
        )
    complexity = policy.complexity_of(state)
    stage_class = STAGE_CLASSES[stage]
    runs = producer_runs(
        state,
        stage,
        phases,
        target,
        extra_producers=extra_producers,
        table=table,
    )
    lead = state.get("execution_mode") == "lead"
    unproved = _has_unbounded_producer(table, runs)

    def independent(tool: str, model: str) -> bool:
        provider = table.provider_of(tool, model)
        return not unproved and provider != policy.UNKNOWN and not _shares_producer(
            table, tool, model, provider, runs
        )

    if selected := runners.stage_selection(stage):
        candidate = policy.Candidate(selected.model, selected.effort)
        reason = _reviewer_refusal(table, runners, selected.tool, candidate, runs, lead=lead)
        if reason or (lead and reading and reading.at_cutoff(selected.tool, selected.model)):
            return None
        return _at(
            table,
            state,
            stage,
            stage_class,
            selected.tool,
            override=selected,
            independent=independent(selected.tool, selected.model),
            reason="" if independent(selected.tool, selected.model) else (
                "producer overlap or unknown provider" if lead else "a producer is unknown, so independence is unproved"
            ),
        )
    eligible = _independent_reviewers(
        table, runners, stage_class, complexity, runs, preference=preference, reading=reading, lead=lead
    )
    if lead and stage_class == "review" and not runners.review:
        configured = table.lead_order("review", table.reviewers)
        eligible.sort(key=lambda pair: configured.index(pair[0]))
    history = [e for e in state.get("history") or [] if isinstance(e, dict)]
    used = {
        tool: sum(
            1
            for e in history
            if e.get("stage") in workflow_rules.CRITIC_STAGES
            and e.get("tool") == tool
            and e.get("verdict") not in (None, "failed", "error")
        )
        for tool, _model in eligible
    }
    text = ""
    if reading is not None:
        text = reading.text(eligible)
        eligible = [pair for pair in eligible if not reading.at_cutoff(*pair)]
    if not eligible:
        return None
    if lead:
        eligible = [pair for pair in eligible if independent(*pair)] or eligible
    chosen = (
        reading.order(eligible, used=used, preferred=(preference or {}).get("tool", ""))
        if reading is not None
        else sorted(eligible, key=lambda pair: (used[pair[0]], configured.index(pair[0])))
    )[0][0]
    selection = _at(
        table,
        state,
        stage,
        stage_class,
        chosen,
        independent=independent(chosen, dict(eligible)[chosen]),
        reason="" if independent(chosen, dict(eligible)[chosen]) else (
            "producer overlap or unknown provider" if lead else "a producer is unknown, so independence is unproved"
        ),
        override=(
            policy.ModelSelection(
                chosen,
                **asdict(
                    preferred_candidate(
                        table,
                        chosen,
                        table.candidate(chosen, stage_class, complexity),
                        preference or {},
                    )
                ),
            )
            if preference and preference.get("tool") == chosen
            else None
        ),
    )
    if selection and preference and chosen == preference.get("tool"):
        selection = replace(selection, label="repository critic preference")
    selection = _route_selection(table, selection, reading)
    return replace(selection, quota=text) if selection and text else selection


def _independent_reviewers(
    table: policy.Policy,
    runners: policy.Runners,
    stage_class: str,
    complexity: str,
    runs: tuple[tuple[str, str], ...],
    *,
    preference: dict[str, str] | None = None,
    reading: quota.Reading | None = None,
    lead: bool = False,
) -> list[tuple[str, str]]:
    """The configured reviewers that pass `_reviewer_refusal`, with their
    model of the cell after its quota route, in list order: independence is
    judged on the model that would run."""
    return [
        (tool, candidate.model)
        for tool in runners.review or table.reviewers
        if (
            candidate := routed(
                table,
                tool,
                preferred_candidate(
                    table,
                    tool,
                    table.candidate(tool, stage_class, complexity),
                    preference or {},
                ),
                reading,
            )
        )
        and not _reviewer_refusal(table, runners, tool, candidate, runs, lead=lead)
    ]


def preferred_candidate(
    table: policy.Policy,
    tool: str,
    candidate: policy.Candidate | None,
    preference: dict[str, str],
) -> policy.Candidate | None:
    """Substitute a repository identity only on its preferred harness."""
    if not candidate or preference.get("tool") != tool:
        return candidate
    model = preference.get("model", candidate.model)
    family = table.harness(tool).family_of(model)
    effort = preference.get(
        "effort",
        (
            family.default_effort or candidate.effort
            if "model" in preference and family
            else candidate.effort
        ),
    )
    resolved = policy.resolve_model_selection(
        table, model=model, effort=effort.strip().lower(), harness=tool,
        stage_class="build", complexity="complex",
    )
    return policy.Candidate(resolved.model, resolved.effort)


def selection_hold_reason(
    table: policy.Policy,
    state: dict[str, Any],
    stage: str = "",
    *,
    phases: tuple[str, ...] = (),
    target: str = "",
    extra_producers: tuple[tuple[str, str], ...] = (),
    reading: quota.Reading | None = None,
) -> str:
    """Why the selection of `stage` (else the record's next stage) with the
    same arguments chose no harness. Every reason starts `usage-limit: `,
    because each names harnesses that are excluded, at the quota cutoff, or
    unavailable."""
    runners = policy.runners_of(state)
    if not policy.effective_build(table, runners):
        return "usage-limit: every build harness is excluded"
    if not stage:
        following = workflow_rules.derive_next_stage(state)
        stage, phases = following.stage, following.phases
    if stage not in workflow_rules.CRITIC_STAGES:
        # With a build harness left, only the quota move chooses none.
        base = select_stage(table, state, stage, phases=phases, target=target)
        stage_class = base.stage_class if base else ""
        pairs = build_pairs(
            table,
            state,
            "light" if stage == "present" else stage_class,
            runners.excluded,
            need=base.need if base else "",
            installed_only=True,
            reading=reading,
        )
        return (
            "usage-limit: every automatic build harness is excluded, unavailable, or "
            f"at the cutoff ({(reading or quota.Reading()).text(pairs)})"
        )
    runs = producer_runs(
        state, stage, phases, target, extra_producers=extra_producers, table=table
    )
    selected = runners.stage_selection(stage)
    if state.get("execution_mode") == "lead":
        reasons = []
        for tool in ([selected.tool] if selected else runners.review or table.reviewers):
            candidate = policy.Candidate(selected.model, selected.effort) if selected else routed(
                table, tool, table.candidate(tool, STAGE_CLASSES[stage], policy.complexity_of(state)), reading
            )
            refusal = _reviewer_refusal(table, runners, tool, candidate, runs, lead=True)
            if not refusal and candidate and reading and reading.at_cutoff(tool, candidate.model):
                refusal = f"{tool} {candidate.model} is at the quota cutoff"
            if refusal:
                reasons.append(refusal)
        return "usage-limit: " + (", ".join(reasons) or "no eligible critic under the selected model restrictions")
    if selected:
        reason = _reviewer_refusal(
            table,
            runners,
            selected.tool,
            policy.Candidate(selected.model, selected.effort),
            runs,
        )
        if reason:
            return f"usage-limit: {reason}"
    reason = (
        "usage-limit: every eligible reviewer is excluded, unavailable, lacks "
        "headless support, or shares a producer's provider"
    )
    independent = _independent_reviewers(
        table,
        runners,
        STAGE_CLASSES[stage],
        policy.complexity_of(state),
        runs,
        reading=reading,
    )
    if reading is None or not independent:
        return reason
    return f"{reason}, or is at the cutoff ({reading.text(independent)})"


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
