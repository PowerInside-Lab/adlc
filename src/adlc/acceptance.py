"""Bind each operator verdict to one part of a frozen acceptance trial."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn

from adlc import documents
from adlc.state import StateError

#: The lifecycle records that `./adlc` rewrites in a feature workspace. They
#: are never trial dependencies: the freeze itself rewrites `adlc.yml`, so a
#: trial row that named it refused every operator answer of its trial.
RECORD_FILES = frozenset({"adlc.yml", "timeline.md"})

DISPOSITIONS = ("accepted", "defects", "not tried", "ended by the operator")
PART_ID = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
HASH = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
TRIAL_COLUMNS = (
    "Part",
    "What the feature promises",
    "What the worker did and saw",
    "What the operator inspects",
    "Dependencies",
)
NON_VERDICTS = frozenset(
    {
        "",
        "explain",
        "still trying",
        "more time",
        "need more time",
        "timeout",
        "timed out",
        "cancelled",
        "canceled",
        "empty",
        "no answer",
        "comment",
        "feedback",
        "report a defect",
        "clarification",
        "continue",
        "ok",
        "okay",
        "end the trial",
        "end this trial",
        "end trial",
        "stop the trial",
        "i end the trial",
        "i end this trial",
        "please end the trial",
    }
)


def _refuse(message: str) -> NoReturn:
    raise StateError(
        message,
        "correct the trial report or answer binding; keep every unanswered part wait open",
    )


def _pending(message: str) -> NoReturn:
    raise StateError(
        message,
        "present the pending part decision and wait for the operator's substantive answer",
        "acceptance",
    )


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _is_record(name: str, *, root: Path | None = None) -> bool:
    """True for a lifecycle record of any feature workspace."""
    from adlc import workspace

    path = PurePosixPath(name)
    features = workspace.features_dir(root) if root is not None else workspace.FEATURES_DIR
    archived = workspace.archive_dir(root) if root is not None else workspace.ARCHIVE_DIR
    return path.name in RECORD_FILES and path.parent.parent in (
        PurePosixPath(features.as_posix()),
        PurePosixPath(archived.as_posix()),
    )


def _implementation_dependencies(
    part: dict[str, Any], *, root: Path | None = None
) -> dict[str, str]:
    return {
        k: v for k, v in part["dependencies"].items() if not _is_record(k, root=root)
    }


def comparable_revision(trial: dict[str, Any], *, root: Path | None = None) -> str:
    """The trial revision without lifecycle-record dependencies.

    A trial frozen before records were excluded keeps their fingerprints, and
    those changed at the freeze; this revision lets such a trial match its
    unchanged implementation and evidence. It equals the revision of a trial
    frozen without them.
    """
    parts = [
        {
            "id": part["id"],
            "evidence": part["evidence"],
            "dependencies": _implementation_dependencies(part, root=root),
        }
        for part in trial["parts"]
    ]
    return _digest({"implementation": trial["implementation"]["tree"], "parts": parts})


def operator_words_problems(words: Any) -> list[str]:
    """Reject known non-verdict responses; review judges arbitrary language."""
    if not isinstance(words, str):
        return ["operator words must be a string"]
    normalized = words.strip().casefold().strip(" .!\u2026")
    if normalized in NON_VERDICTS or normalized.endswith("?"):
        return [
            "feedback, defect intent without a description, clarification, and unanswered input are not a part verdict"
        ]
    return []


def _path(root: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or not value or "\x00" in value:
        _refuse("trial paths must be repository-relative file paths")
    resolved = root / path
    if not resolved.resolve().is_relative_to(root.resolve()):
        _refuse("trial paths must stay inside the repository")
    return resolved


def _table_rows(root: Path, report: str) -> list[list[str]]:
    """Return the cells of each part row of the report's Trial table."""
    try:
        text = _path(root, report).read_text(encoding="utf-8")
    except OSError as error:
        _refuse(f"cannot read trial report: {error}")
    sections = re.findall(r"^## Trial\s*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if len(sections) != 1:
        _refuse(
            "the report needs exactly one ## Trial section with a finite part table"
        )
    rows = [
        documents.table_cells(line)
        for line in sections[0].splitlines()
        if line.strip().startswith("|")
    ]
    if len(rows) < 3 or tuple(rows[0]) != TRIAL_COLUMNS:
        _refuse(
            "the Trial table needs Part, promise, worker evidence, operator inspection, and Dependencies columns"
        )
    return rows[2:]


def _part_row(root: Path, report: str, part_id: str) -> list[str]:
    for cells in _table_rows(root, report):
        if len(cells) == len(TRIAL_COLUMNS) and cells[0].strip("`") == part_id:
            return cells
    _refuse(f"the trial report has no row for part {part_id}")


def part_cells(root: Path, report: str, part_id: str) -> dict[str, str]:
    """Return one part's promise and evidence cells as the report writes them."""
    cells = _part_row(root, report, part_id)
    return {"promise": cells[1], "evidence": cells[2]}


def read_parts(root: Path, report: str) -> list[dict[str, Any]]:
    """Read only the Trial table; answers and setup logs do not change it."""
    parts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for cells in _table_rows(root, report):
        if len(cells) != len(TRIAL_COLUMNS) or any(not cell for cell in cells):
            _refuse(
                "every trial part needs its ID, promise, evidence, inspection, and dependencies"
            )
        identifier = cells[0].strip("`")
        if (
            len(identifier) > 64
            or not PART_ID.fullmatch(identifier)
            or identifier in seen
        ):
            _refuse(
                "trial part IDs must be distinct lowercase names of at most 64 characters"
            )
        seen.add(identifier)
        dependencies: dict[str, str] = {}
        if cells[4] != "*":
            for raw in cells[4].split(","):
                name = raw.strip().strip("`")
                if _is_record(name, root=root):
                    continue
                path = _path(root, name)
                if not path.is_file():
                    _refuse(
                        f"trial dependency {name!r} must name an existing file; use * for uncertain coverage"
                    )
                data = path.read_bytes()
                if path.suffix == ".json":
                    data = data.rstrip(b"\r\n")
                dependencies[name] = hashlib.sha256(data).hexdigest()
        parts.append(
            {"id": identifier, "evidence": _digest(cells), "dependencies": dependencies}
        )
    if not parts:
        _refuse("a trial inventory must not be empty")
    return parts


def snapshot(
    root: Path, record: dict[str, Any], run: dict[str, Any], report: str
) -> dict[str, Any]:
    from adlc import affected, workspace

    if not _path(root, report).is_relative_to(
        root / workspace.relative_workspace_dir(root, str(record["slug"]))
    ):
        _refuse("the trial report belongs inside this feature workspace")
    parts = read_parts(root, report)
    tree = affected.tree_hash(root, str(record["slug"]))
    if not HASH.fullmatch(tree):
        _refuse("the trial implementation tree is unresolved")
    from adlc import state

    return {
        "revision": _digest({"implementation": tree, "parts": parts}),
        "implementation": {"commit": state.head(root), "tree": tree},
        "report": report,
        "run": run["seq"],
        "parts": parts,
    }


def _trials(record: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        row["trial"]
        for row in [*(record.get("history") or []), *(record.get("execution") or [])]
        if isinstance(row, dict) and isinstance(row.get("trial"), dict)
    ]


def _decision(record: dict[str, Any], identifier: str) -> dict[str, Any]:
    return next(
        (d for d in record.get("decisions") or [] if d.get("id") == identifier), {}
    )


def _part_answers(
    record: dict[str, Any], trial: dict[str, Any], identifier: str
) -> list[dict[str, Any]]:
    """Later trials at the same revision do not change completed coverage."""
    end = next(
        (
            entry.get("seq")
            for entry in record.get("history") or []
            if entry.get("trial", {}).get("run") == trial["run"]
        ),
        None,
    )
    return [
        decision
        for decision in record.get("decisions") or []
        if isinstance(decision.get("acceptance"), dict)
        and decision["acceptance"].get("revision") == trial["revision"]
        and decision["acceptance"].get("part") == identifier
        and type(decision["acceptance"].get("wait")) is int
        and decision["acceptance"]["wait"] > trial["run"]
        and (end is None or decision["acceptance"]["wait"] < end)
    ]


def answers(
    record: dict[str, Any], trial: dict[str, Any], *, root: Path | None = None
) -> list[dict[str, Any]]:
    """Return one checked answer per part, in inventory order."""
    found: list[dict[str, Any]] = []
    waits_used: set[int] = set()
    for part in trial["parts"]:
        matches = _part_answers(record, trial, part["id"])
        retained = part.get("retained")
        if retained:
            if matches:
                _refuse(f"part {part['id']} has both a retained and a new answer")
            matches = [_decision(record, retained["decision"])]
        if not matches or not matches[0]:
            _pending(f"part {part['id']} needs its bound operator answer")
        if len(matches) != 1:
            _refuse(f"part {part['id']} needs exactly one bound operator answer")
        decision = matches[0]
        binding = decision.get("acceptance") or {}
        errors = binding_problems(record, decision)
        if errors or binding.get("part") != part["id"]:
            _refuse(errors[0] if errors else "the answer names the wrong part")
        if not retained and binding["wait"] <= trial["run"]:
            _refuse("a part answer must use a wait opened inside this trial run")
        if binding["wait"] in waits_used:
            _refuse("a part wait cannot be reused")
        waits_used.add(binding["wait"])
        if retained:
            originals = [
                t for t in _trials(record) if t["revision"] == binding["revision"]
            ]
            original = next(
                (
                    t
                    for t in originals
                    if any(p["id"] == part["id"] for p in t["parts"])
                ),
                None,
            )
            source = (
                next((p for p in original["parts"] if p["id"] == part["id"]), {})
                if original
                else {}
            )
            # The Lead explains edits within the declared files at preparation.
            # A record read can check the declaration against the original trial.
            if (
                not original
                or _implementation_dependencies(part, root=root).keys()
                != _implementation_dependencies(source, root=root).keys()
                or not retained.get("reason", "").strip()
            ):
                _refuse(
                    "a retained answer needs its original snapshot and concrete unchanged evidence"
                )
        found.append(decision)
    return found


def _contents(root: Path, tree: str, paths: list[str]) -> list[str | None]:
    """The object name of each path in `tree`, `None` where the tree lacks it."""
    result = subprocess.run(
        ["git", "cat-file", "--batch-check=%(objectname)"],
        cwd=root,
        input="".join(f"{tree}:{path}\n" for path in paths),
        capture_output=True,
        text=True,
        check=True,
    )
    return [
        None if line.endswith(" missing") else line
        for line in result.stdout.splitlines()
    ]


def _feature_paths_differ(
    root: Path,
    record: dict[str, Any],
    current_base: str,
    current: dict[str, Any],
    old: dict[str, Any],
) -> bool:
    """True when a file that the feature changed differs from the old trial.

    The files are those that the feature changed against the default branch
    as of the old trial (committed, and uncommitted when it was frozen) and as
    of now, outside its record folder; a file that main changed alone is not
    among them. The content is that of the two saved implementation trees, so
    the old side is what the operator judged, not what the old commit holds.

    Use the old commit for a path that the old trial omitted as inert.
    Treating it as absent could invalidate every whole-feature answer when
    only the target branch changed which paths a check reads.
    """
    from adlc import affected, workspace

    commit = old["implementation"]["commit"]
    then = old["implementation"]["tree"]
    if not affected.is_tree(root, then):
        raise ValueError("the implementation tree that the operator judged is gone")
    folder = workspace.relative_workspace_dir(root, str(record["slug"])).as_posix()
    left_out = affected.inert_checker_of(root, then)
    paths = sorted(
        {
            path
            for path in (
                *affected._git(
                    root,
                    "diff",
                    "--name-only",
                    "--no-renames",
                    "-z",
                    affected.selection_base(root, tip=commit, feature=record),
                    commit,
                    "--",
                ),
                *(
                    path
                    for path in affected._git(
                        root,
                        "diff",
                        "--name-only",
                        "--no-renames",
                        "-z",
                        commit,
                        then,
                        "--",
                    )
                    if not left_out(path)
                ),
                *affected.change_set(root, current_base),
            )
            if not path.startswith(folder + "/")
            and not affected.is_inert(path, root=root)
        }
    )
    judged = [
        committed if left_out(path) else saved
        for path, saved, committed in zip(
            paths,
            _contents(root, then, paths),
            _contents(root, commit, paths),
            strict=True,
        )
    ]
    return judged != _contents(root, current["implementation"]["tree"], paths)


def _not_kept(
    root: Path,
    record: dict[str, Any],
    part: dict[str, Any],
    current: dict[str, Any],
    source: dict[str, Any],
    old: dict[str, Any],
) -> str | None:
    """Why `part` cannot keep the answer given for `source`, else `None`.

    The Lead compares the actual edit with the result the operator judged.
    A named file can also supply unrelated results. Keep its fingerprint in
    each revision, but require the same declaration for explicit retention.
    With `*` only the feature-wide comparison can establish coverage.
    """
    from adlc import affected

    dependencies = _implementation_dependencies(part, root=root)
    if dependencies.keys() != _implementation_dependencies(source, root=root).keys():
        return "the list of named dependency files changed"
    if part.get("evidence") != source.get("evidence"):
        try:
            then = _part_row(root, old["report"], part["id"])
            now = _part_row(root, current["report"], part["id"])
        except StateError:
            return "the earlier or the new trial report has no row for the part"
        if _digest(then) != source.get("evidence"):
            return "the earlier trial report changed after its trial was frozen"
        if (then[1], then[4]) != (now[1], now[4]):
            return "the promise or the dependencies cell changed"
    if (
        dependencies
        or current["implementation"]["tree"] == old["implementation"]["tree"]
    ):
        return None
    try:
        base = affected.selection_base(root, feature=record)
        if not _feature_paths_differ(root, record, base, current, old):
            return None
    except (subprocess.CalledProcessError, ValueError, OSError) as error:
        return f"the files that the feature changed cannot be compared: {error}"
    return "a file that the feature changed is different"


def prepare(
    root: Path,
    record: dict[str, Any],
    run: dict[str, Any],
    report: str,
    retain: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Freeze before presentation; a restart reuses the same snapshot."""
    current = snapshot(root, record, run, report)
    previous = run.get("trial")
    if previous:
        if (
            comparable_revision(previous, root=root) != current["revision"]
            or previous["report"] != report
        ):
            _refuse(
                "the presented trial inventory, implementation, or evidence changed; restore it and record defects before remediation"
            )
        if retain:
            _refuse("retain part answers only when preparing a new trial revision")
        return previous
    previous_trials = sorted(_trials(record), key=lambda t: t["run"])
    if previous_trials:
        old = previous_trials[-1]
        if not {p["id"] for p in old["parts"]} <= {p["id"] for p in current["parts"]}:
            _refuse(
                "a new trial revision cannot silently remove a previously presented part"
            )
        if comparable_revision(old, root=root) == current["revision"] and any(
            row.get("kind") == "abandoned" and row.get("seq") == old["run"]
            for row in record.get("execution") or []
        ):
            requested = {value.partition("=")[0] for value in retain}
            retain += tuple(
                (
                    f"{part['id']}={part['retained']['reason']}"
                    if part.get("retained")
                    else f"{part['id']}=The restarted trial has unchanged implementation and evidence fingerprints."
                )
                for part in old["parts"]
                if part["id"] not in requested
                and (part.get("retained") or _part_answers(record, old, part["id"]))
            )
        used: set[str] = set()
        for value in retain:
            identifier, separator, reason = value.partition("=")
            if not separator or not reason.strip() or identifier in used:
                _refuse(
                    "--retain-part needs one distinct part=concrete unchanged evidence value per retained answer"
                )
            used.add(identifier)
            from adlc import linear

            linear.refuse_secret_shaped(reason, "--retain-part")
            part = next((p for p in current["parts"] if p["id"] == identifier), None)
            source = next((p for p in old["parts"] if p["id"] == identifier), None)
            if part is None or source is None:
                _refuse(f"part {identifier} has no earlier answer to retain")
            problem = _not_kept(root, record, part, current, source, old)
            if problem:
                _refuse(f"part {identifier} cannot keep its answer: {problem}")
            candidates = _part_answers(record, old, identifier)
            if source.get("retained"):
                candidates = [_decision(record, source["retained"]["decision"])]
            if (
                len(candidates) != 1
                or candidates[0].get("acceptance", {}).get("disposition")
                not in DISPOSITIONS
            ):
                _refuse(
                    "only a previously answered, unchanged part can retain its verdict"
                )
            part["retained"] = {
                "decision": candidates[0]["id"],
                "reason": reason.strip(),
            }
    elif retain:
        _refuse("there is no earlier trial answer to retain")
    run["trial"] = current
    return current


def _answer(
    record: dict[str, Any], trial: dict[str, Any], part: dict[str, Any]
) -> dict[str, Any] | None:
    """Return the decision that answers a part, or None while it is pending.

    A retained part is answered by its original decision, another part by its
    bound answer; `answers` checks that decision before completion.
    """
    retained = part.get("retained")
    if retained:
        return _decision(record, retained["decision"])
    matches = _part_answers(record, trial, part["id"])
    return matches[0] if matches else None


def _answered_parts(
    record: dict[str, Any], trial: dict[str, Any]
) -> list[tuple[int, dict[str, Any]]]:
    """Return each answered part with its position in the trial."""
    return [
        (position, part)
        for position, part in enumerate(trial["parts"], 1)
        if _answer(record, trial, part) is not None
    ]


def next_part(record: dict[str, Any], trial: dict[str, Any]) -> str:
    for part in trial["parts"]:
        if _answer(record, trial, part) is None:
            return str(part["id"])
    return ""


def progress(record: dict[str, Any], trial: dict[str, Any], part_id: str) -> str:
    """Return a part's one progress text, such as `part 3 of 5; 2 answered: 1,4`.

    `wait open` prints it, and the question hook requires it. It names the answered positions, not only their count, because
    retained answers need not be consecutive. The positions have no spaces, so
    the text stays within the question's 20-word sentence limit for any number
    of parts.
    """
    parts = trial["parts"]
    position = next((n for n, part in enumerate(parts, 1) if part["id"] == part_id), 0)
    if not position:
        _refuse(f"part {part_id} is not in the frozen trial")
    answered = [str(n) for n, _part in _answered_parts(record, trial)]
    text = f"part {position} of {len(parts)}; {len(answered)} answered"
    return f"{text}: {','.join(answered)}" if answered else text


def presentation(
    root: Path, record: dict[str, Any], trial: dict[str, Any], part_id: str
) -> list[str]:
    """Return the lines `wait open` prints for a part wait, so the question
    copies the progress text and real report lines."""
    cells = part_cells(root, trial["report"], part_id)
    answered = [
        f"{n} {part['id']}{' (retained)' if part.get('retained') else ''}"
        for n, part in _answered_parts(record, trial)
    ]
    return [
        f"acceptance progress: {progress(record, trial, part_id)}",
        f"answered parts: {', '.join(answered) or 'none'}",
        f"promise: {cells['promise']}",
        f"evidence: {cells['evidence']}",
    ]


def answer_binding(
    record: dict[str, Any],
    row: dict[str, Any],
    disposition: str,
    words: str,
    reason: str,
) -> dict[str, Any]:
    if disposition not in DISPOSITIONS:
        _refuse(f"an acceptance wait needs --disposition from {DISPOSITIONS}")
    errors = operator_words_problems(words)
    if errors:
        _pending(errors[0])
    if disposition == "not tried" and not reason.strip():
        _refuse("not tried needs --reason with the missing evidence")
    binding = row.get("acceptance")
    if not isinstance(binding, dict):
        _refuse(
            "this unfinished old wait needs its named part and trial report before an answer"
        )
    if any(
        d.get("acceptance", {}).get("wait") == row["seq"]
        for d in record.get("decisions") or []
    ):
        _refuse("this acceptance wait already has an answer")
    return {
        **binding,
        "wait": row["seq"],
        "disposition": disposition,
        **({"reason": reason.strip()} if reason else {}),
    }


def completion(
    record: dict[str, Any],
    trial: dict[str, Any],
    verdict: str,
    findings: list[str],
    *,
    ended: bool = False,
    words: str = "",
    acknowledge_untried: bool = False,
    acknowledge_defects: bool = False,
    root: Path | None = None,
) -> list[dict[str, Any]]:
    if verdict not in ("accepted", "defects"):
        _refuse("a trial result must be accepted or defects")
    checked = answers(record, trial, root=root)
    dispositions = [d["acceptance"]["disposition"] for d in checked]
    untried = any(d in ("not tried", "ended by the operator") for d in dispositions)
    defects = "defects" in dispositions or bool(findings)
    if verdict == "defects" and not findings:
        _refuse("`defects` files at least one finding")
    if ended:
        errors = operator_words_problems(words)
        if errors:
            _pending(
                "an explicit operator end needs the stated overall result in the operator's words"
            )
        if verdict == "accepted" and (
            (untried and not acknowledge_untried)
            or (defects and not acknowledge_defects)
        ):
            _pending(
                "explicit overall acceptance must acknowledge untried parts and unresolved defects"
            )
    else:
        if words or acknowledge_untried or acknowledge_defects:
            _refuse(
                "overall words and acknowledgements belong only to an explicit --end-trial; normal approval uses the part answers"
            )
        if untried:
            _pending(
                "untried or ended parts need an explicit operator end and stated overall result"
            )
        expected = "defects" if defects else "accepted"
        if verdict != expected or (verdict == "accepted" and findings):
            _refuse(f"the checked part answers require verdict {expected}")
    return checked


def binding_problems(record: dict[str, Any], decision: dict[str, Any]) -> list[str]:
    binding = decision.get("acceptance")
    if not isinstance(binding, dict) or set(binding) - {
        "part",
        "revision",
        "wait",
        "disposition",
        "reason",
    }:
        return ["invalid acceptance decision binding"]
    if not {"part", "revision", "wait", "disposition"} <= set(binding):
        return ["acceptance decision binding is incomplete"]
    if (
        not isinstance(binding["part"], str)
        or not PART_ID.fullmatch(binding["part"])
        or len(binding["part"]) > 64
    ):
        return ["acceptance binding has an invalid part ID"]
    if not isinstance(binding["revision"], str) or not HASH.fullmatch(
        binding["revision"]
    ):
        return ["acceptance binding has an invalid revision"]
    if type(binding["wait"]) is not int or binding["disposition"] not in DISPOSITIONS:
        return ["acceptance binding has an invalid wait or disposition"]
    if (
        decision.get("decided_by") != "user"
        or decision.get("stage") != "accept"
        or decision.get("class") != "product"
    ):
        return ["a part verdict must be the operator's acceptance decision"]
    errors = operator_words_problems(decision.get("decision"))
    if (
        binding["disposition"] == "not tried"
        and not str(binding.get("reason") or "").strip()
    ):
        errors.append("not tried needs a reason")
    wait = next(
        (r for r in record.get("execution") or [] if r.get("seq") == binding["wait"]),
        {},
    )
    if (wait.get("kind"), wait.get("reason")) != (
        "human-wait",
        "acceptance",
    ) or not wait.get("ended"):
        errors.append("the part answer needs a closed acceptance wait")
    if wait.get("acceptance") != {
        "part": binding["part"],
        "revision": binding["revision"],
    }:
        errors.append("the part answer and wait name different parts or revisions")
    if wait.get("ended") != decision.get("at"):
        errors.append("the acceptance answer must close its wait atomically")
    return errors


def end_problems(value: Any) -> list[str]:
    if not isinstance(value, dict) or set(value) != {
        "revision",
        "result",
        "acknowledge_untried",
        "acknowledge_defects",
    }:
        return [
            "the trial end decision needs revision, result, and both acknowledgement flags"
        ]
    if (
        not isinstance(value["revision"], str)
        or not HASH.fullmatch(value["revision"])
        or value["result"] not in ("accepted", "defects")
    ):
        return [
            "the trial end decision needs a valid revision and stated overall result"
        ]
    if (
        type(value["acknowledge_untried"]) is not bool
        or type(value["acknowledge_defects"]) is not bool
    ):
        return ["trial end acknowledgement flags must be booleans"]
    return []


def entry_problems(
    record: dict[str, Any], entry: dict[str, Any], *, root: Path | None = None
) -> list[str]:
    """Use the same coverage check for completion, record reads, and close."""
    errors = trial_problems(entry.get("trial"))
    if errors:
        return errors
    end = _decision(record, str(entry.get("trial_end") or ""))
    binding = end.get("acceptance_end") or {}
    retained = "trial_end_retained" in entry
    if "trial_end" in entry:
        errors = end_problems(binding)
        if errors:
            return errors
        # A retained end was written at the earlier entry's instant and
        # revision; that entry's own check binds it to the trial it ended.
        if (
            end.get("decided_by") != "user"
            or end.get("stage") != "accept"
            or binding["result"] != entry.get("verdict")
            or (
                not retained
                and (
                    end.get("at") != entry.get("finished")
                    or binding["revision"] != entry["trial"]["revision"]
                )
            )
        ):
            return [
                "the overall trial result needs its matching atomic operator end decision"
            ]
        if retained:
            errors = retained_end_problems(record, entry, root=root)
            if errors:
                return errors
    elif retained:
        return ["a retained trial end needs the end decision it keeps"]
    try:
        completion(
            record,
            entry["trial"],
            entry.get("verdict", ""),
            entry.get("findings") or [],
            ended=bool(end),
            words=end.get("decision", ""),
            acknowledge_untried=binding.get("acknowledge_untried", False),
            acknowledge_defects=binding.get("acknowledge_defects", False),
            root=root,
        )
    except StateError as error:
        return [str(error)]
    return []


def retained_end_problems(
    record: dict[str, Any], entry: dict[str, Any], *, root: Path | None = None
) -> list[str]:
    """Check `trial_end_retained` on an entry whose trial is valid.

    An earlier explicit end stands for a new trial only when every part keeps
    that earlier trial's own answer and the new report files no finding.
    Finding IDs never repeat in a feature, so a new finding is always a defect
    the earlier end did not acknowledge.
    """
    retained = entry.get("trial_end_retained")
    if (
        not isinstance(retained, dict)
        or set(retained) != {"entry", "reason"}
        or type(retained["entry"]) is not int
        or not isinstance(retained["reason"], str)
        or not retained["reason"].strip()
    ):
        return [
            "a retained trial end needs its earlier accept entry and the reason it is unchanged"
        ]
    # Only an entry before this one counts, which also ends the recursion
    # through `entry_problems`; a completion not yet written follows them all.
    history = [row for row in record.get("history") or [] if isinstance(row, dict)]
    position = next(
        (index for index, row in enumerate(history) if row is entry), len(history)
    )
    earlier = next(
        (row for row in history[:position] if row.get("seq") == retained["entry"]),
        None,
    )
    if (
        earlier is None
        or earlier.get("stage") != "accept"
        or earlier.get("trial_end") != entry.get("trial_end")
        or entry_problems(record, earlier, root=root)
    ):
        return [
            "a retained trial end needs the valid earlier accept entry that recorded the same end"
        ]
    if entry.get("findings"):
        return [
            "a new finding needs a new explicit operator end; the earlier end did not acknowledge it"
        ]
    kept = {
        part["id"]: decision["id"]
        for part, decision in zip(
            earlier["trial"]["parts"],
            answers(record, earlier["trial"], root=root),
            strict=True,
        )
    }
    if any(
        (part.get("retained") or {}).get("decision") != kept.get(part["id"])
        for part in entry["trial"]["parts"]
    ):
        return [
            "a retained trial end needs every part to retain its answer from that earlier trial"
        ]
    return []


def retained_end(
    record: dict[str, Any],
    trial: dict[str, Any],
    verdict: str,
    findings: list[str],
    *,
    root: Path | None = None,
) -> dict[str, Any] | None:
    """Return the entry keys that keep the latest earlier explicit end this
    trial satisfies, or None when the operator must state a new end."""
    for earlier in reversed(record.get("history") or []):
        if (
            not isinstance(earlier, dict)
            or earlier.get("stage") != "accept"
            or "trial_end" not in earlier
            or type(earlier.get("seq")) is not int
        ):
            continue
        keys = {
            "trial_end": earlier["trial_end"],
            "trial_end_retained": {
                "entry": earlier["seq"],
                "reason": f"every part retains its answer from accept entry "
                f"{earlier['seq']} and the report files no finding",
            },
        }
        candidate = {
            "stage": "accept",
            "verdict": verdict,
            "findings": findings,
            "trial": trial,
            **keys,
        }
        if not entry_problems(record, candidate, root=root):
            return keys
    return None


def trial_problems(trial: Any) -> list[str]:
    if not isinstance(trial, dict) or set(trial) != {
        "revision",
        "implementation",
        "report",
        "run",
        "parts",
    }:
        return ["trial needs revision, implementation, report, run, and parts"]
    if not isinstance(trial["revision"], str) or not HASH.fullmatch(trial["revision"]):
        return ["trial revision must be a content fingerprint"]
    implementation = trial["implementation"]
    if (
        not isinstance(implementation, dict)
        or set(implementation) != {"commit", "tree"}
        or not isinstance(implementation["tree"], str)
        or not HASH.fullmatch(implementation["tree"])
        or not isinstance(implementation["commit"], str)
    ):
        return ["trial implementation needs its commit and resolved tree"]
    report = trial["report"]
    if (
        not isinstance(report, str)
        or Path(report).is_absolute()
        or ".." in Path(report).parts
        or not report
    ):
        return ["trial report must be a repository-relative path"]
    if (
        type(trial["run"]) is not int
        or trial["run"] < 1
        or not isinstance(trial["parts"], list)
        or not trial["parts"]
    ):
        return ["trial needs its run sequence and nonempty ordered parts"]
    seen: set[str] = set()
    for part in trial["parts"]:
        if (
            not isinstance(part, dict)
            or not {"id", "evidence", "dependencies"} <= set(part)
            or set(part) - {"id", "evidence", "dependencies", "retained"}
        ):
            return ["trial part needs its ID, evidence fingerprint, and dependencies"]
        identifier = part["id"]
        if (
            not isinstance(identifier, str)
            or len(identifier) > 64
            or not PART_ID.fullmatch(identifier)
            or identifier in seen
        ):
            return ["trial part IDs must be valid and distinct"]
        seen.add(identifier)
        if (
            not isinstance(part["evidence"], str)
            or not HASH.fullmatch(part["evidence"])
            or not isinstance(part["dependencies"], dict)
        ):
            return ["trial part evidence and dependencies must be fingerprints"]
        for path, digest in part["dependencies"].items():
            if (
                not isinstance(path, str)
                or not path
                or Path(path).is_absolute()
                or ".." in Path(path).parts
                or not isinstance(digest, str)
                or not HASH.fullmatch(digest)
            ):
                return [
                    "trial dependencies need repository-relative paths and fingerprints"
                ]
        if "retained" in part:
            retained = part["retained"]
            if (
                not isinstance(retained, dict)
                or set(retained) != {"decision", "reason"}
                or not re.fullmatch(r"D[1-9][0-9]*", str(retained["decision"]))
                or not isinstance(retained["reason"], str)
                or not retained["reason"].strip()
            ):
                return [
                    "retained parts need an original decision ID and unchanged-evidence reason"
                ]
    base_parts = [
        {k: v for k, v in p.items() if k != "retained"} for p in trial["parts"]
    ]
    if trial["revision"] != _digest(
        {"implementation": implementation["tree"], "parts": base_parts}
    ):
        return [
            "trial revision disagrees with its implementation and part fingerprints"
        ]
    return []


def record_problems(
    record: dict[str, Any], *, root: Path | None = None
) -> list[str]:
    """Validate new metadata; completed historical trials need no new fields."""
    found: list[str] = []
    if any(
        not isinstance(record.get(key) or [], list)
        or any(not isinstance(row, dict) for row in record.get(key) or [])
        for key in ("execution", "history", "decisions")
    ):
        return []  # The existing shape validators report these malformed lists.
    for decision in record.get("decisions") or []:
        if "acceptance" in decision:
            found += binding_problems(record, decision)
        if "acceptance_end" in decision:
            found += end_problems(decision["acceptance_end"])
            found += operator_words_problems(decision.get("decision"))
            if (
                decision.get("decided_by") != "user"
                or decision.get("stage") != "accept"
                or decision.get("class") != "product"
            ):
                found.append(
                    "a trial end must be the operator's product decision during accept"
                )
    if found:
        return found
    for row in [*(record.get("execution") or []), *(record.get("history") or [])]:
        if not isinstance(row, dict):
            continue
        if "trial" in row:
            errors = trial_problems(row["trial"])
            found += errors
            if row.get("stage") != "accept":
                found.append("trial metadata belongs only to accept")
            if (
                row.get("kind") in ("run", "abandoned")
                and not errors
                and row["trial"]["run"] != row.get("seq")
            ):
                found.append("the trial snapshot must name its own run")
            if not errors and row in (record.get("history") or []):
                found += entry_problems(record, row, root=root)
        elif "trial_end" in row or "trial_end_retained" in row:
            found.append("an explicit trial end needs its frozen trial")
        if "acceptance" in row:
            binding = row["acceptance"]
            if (
                row.get("kind") != "human-wait"
                or row.get("reason") != "acceptance"
                or not isinstance(binding, dict)
                or set(binding) != {"part", "revision"}
            ):
                found.append(
                    "acceptance wait metadata needs part and revision on an acceptance human wait"
                )
            elif not any(
                not trial_problems(t)
                and t["revision"] == binding["revision"]
                and t["run"] < row.get("seq", 0)
                and any(p["id"] == binding["part"] for p in t["parts"])
                for t in _trials(record)
            ):
                found.append("acceptance wait names no frozen trial part")
            if (
                row.get("ended")
                and len(
                    [
                        d
                        for d in record.get("decisions") or []
                        if d.get("acceptance", {}).get("wait") == row.get("seq")
                    ]
                )
                != 1
            ):
                found.append("a closed part wait needs exactly one operator decision")
    return found


def status_lines(record: dict[str, Any]) -> list[str]:
    trials = _trials(record)
    if not trials:
        return []
    trial = max(trials, key=lambda t: t["run"])
    if trial_problems(trial):
        return ["Acceptance parts: invalid trial metadata"]
    lines = [f"Acceptance parts (revision {trial['revision'][:12]}):"]
    for position, part in enumerate(trial["parts"], 1):
        decision = _answer(record, trial, part) or {}
        disposition = decision.get("acceptance", {}).get("disposition", "pending")
        suffix = " (retained)" if part.get("retained") else ""
        lines.append(
            f"  {position}/{len(trial['parts'])} {part['id']}: {disposition}{suffix}"
        )
    return lines
