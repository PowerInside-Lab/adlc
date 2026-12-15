"""What a plan, a review, and an operator note must contain to be recorded.

The record links to these files and depends on what is inside them. A review
entry stores the finding ids the review defined; a history entry stores the
phase identifiers it covered; a review filename repeats a phase identifier when
the review is a repeat. Those links are permanent, so they are read out of the
document rather than typed next to it: a typed id that drifts from the document
is a link no later reader can follow, and nothing else in the record can say
which of the two is wrong.

This module also holds the security classification as code. The procedure in
`.agents/skills/adlc/references/security-severity.md` is the one a human reads;
`MATRIX` is the same table. No test compares the two, so a change to one must
change the other in the same commit. The vocabulary is semantic — `anyone`, `customer`,
`operator`, `infrastructure`; `data`, `product`, `evidence`; `act`, `attend`,
`track-with-trigger`, `track` — because a reader of one finding should not have
to open a legend to learn what `B × 2` meant.
"""

from __future__ import annotations

import builtins
import posixpath
import re
import subprocess
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from adlc import lifecycle, workflow_rules

# --- the security classification -------------------------------------------------

#: Who the attacker must already be, weakest precondition first. The first one
#: that can execute the exploit is the finding's attacker.
ATTACKERS: tuple[str, ...] = ("anyone", "customer", "operator", "infrastructure")
#: The worst direct result, most severe first.
IMPACTS: tuple[str, ...] = ("data", "product", "evidence")
#: What the finding's classification requires. Only `act` blocks the next
#: stage until the finding is fixed.
ACTIONS: tuple[str, ...] = ("act", "attend", "track-with-trigger", "track")

#: `MATRIX[impact][attacker]` — the same cells as the standard's table.
MATRIX: dict[str, dict[str, str]] = {
    "data": {
        "anyone": "act",
        "customer": "act",
        "operator": "track",
        "infrastructure": "track",
    },
    "product": {
        "anyone": "act",
        "customer": "attend",
        "operator": "track",
        "infrastructure": "track",
    },
    "evidence": {
        "anyone": "attend",
        "customer": "track-with-trigger",
        "operator": "track",
        "infrastructure": "track",
    },
}


def classify(attacker: str, impact: str) -> str:
    """The action the two closed questions produce.

    Raises `ValueError` on a word outside the vocabulary. This module is read by
    the state store, so it raises the standard error rather than the CLI's
    refusal type; the caller turns it into a refusal.
    """
    attacker, impact = attacker.strip().lower(), impact.strip().lower()
    if attacker not in ATTACKERS:
        raise ValueError(f"attacker {attacker!r} is not one of {list(ATTACKERS)}")
    if impact not in IMPACTS:
        raise ValueError(f"impact {impact!r} is not one of {list(IMPACTS)}")
    return MATRIX[impact][attacker]


def listed_value(text: str, values: Iterable[str]) -> str:
    """The longest of `values` that `text` starts with, or `""`.

    A field, a cell, or a line holds one listed value, and a reason, a decision
    id, punctuation, or emphasis and code marks around it say nothing the
    completion needs. The one reader gives the completion, the brief, and the
    resolve stage the same value. The match is case-insensitive and the value
    ends at the end of the text or before a character that is no letter, digit,
    or hyphen, so `structural` is not `struct`-anything, `track-with-trigger`
    is not `track`, and `approve with changes` is not `approve`.
    A text that starts with no listed value gives `""` and stays refused.
    """
    start = text.strip().lstrip("*_` ").lower()
    for value in sorted(values, key=len, reverse=True):
        if start.startswith(value.lower()) and not re.match(
            r"[A-Za-z0-9-]", start[len(value) :]
        ):
            return value
    return ""


# --- findings --------------------------------------------------------------------

#: A finding's heading: `### F3 — <label> — <title>`. The id is the permanent
#: link; the label and the title are for the reader. `K` is a simplicity
#: finding: the simplicity criteria are a review criterion of every review, so
#: its findings need an id a reader can pick out of a report the way `S`
#: already is.
_FINDING_HEADING = re.compile(
    rf"^###\s+([{''.join(lifecycle.FINDING_LETTERS)}]\d+)\s*(?:—|--|-)\s*(.*)$"
)
_FIELD = re.compile(
    r"^-\s*(Attacker|Impact|Action|Class|Scope revision|Pre-filter)\s*:\s*(.+?)\.?\s*$",
    re.IGNORECASE,
)

#: How a finding relates to the approved scope: the Linear issue for the review
#: of the specification, `spec.md` for every later review (and `plan.md` also
#: for the code review), the authoritative specifications, the `AGENTS.md`
#: invariants, and the recorded operator decisions. `addition` and `wrong-requirement` make the finding the
#: operator's at every stops entry, because reviews added limits and guards that
#: no request contained, and resolve applied 83% of 532 findings by default.
SCOPE_REVISIONS: tuple[str, ...] = ("none", "addition", "wrong-requirement")

#: The one pre-filter a security finding can state. The other two pre-filters
#: (accepted decision, duplicate) produce no finding, so no finding states them.
DEPLOYMENT_STATE = "deployment-state"

#: The severity words a finding heading may lead with. `Blocking` is the review
#: template's own top word, so the workflow can name it.
#: The severity words an `F` or `K` heading may lead with, strongest first. The
#: parser reads one of these or nothing, and `finding_problems` refuses nothing:
#: `Profile.asks` routes by the word, so a heading without one would make the
#: finding the agent's by omission.
SEVERITY_WORDS: tuple[str, ...] = ("Blocking", "High", "Medium", "Low")
_SEVERITY_WORDS: frozenset[str] = frozenset(SEVERITY_WORDS)

#: The classes a review may state on a finding. The template allows the two
#: that make a finding the operator's; an unstated class is the agent's, and a
#: stated word outside these is refused rather than read as the agent's.
STATED_CLASSES: tuple[str, ...] = ("product", "engineering-structural")

#: The decision a review proposes for one finding, which the resolve cycle
#: starts from. Two forms are legal because the documents already carry two:
#: every review written so far states it as a bare paragraph line, and the
#: review template standardizes the bullet. Reading only the bullet would make
#: the brief's summary silent about every finding written before the template existed.
#:
#: The text is kept exactly as the reviewer wrote it — the value is a sentence
#: a human wrote for another human, and a normalized copy would be a second,
#: worse record of it.
_PROPOSED = re.compile(r"^-?\s*Proposed\s+decision\s*:\s*(.+?)\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class Finding:
    """One finding as the review report states it."""

    id: str
    title: str
    attacker: str = ""
    impact: str = ""
    action: str = ""
    proposed: str = ""
    klass: str = ""
    scope_revision: str = ""
    prefilter: str = ""

    @property
    def revision(self) -> str:
        """The scope revision the review states, `none` when it states none.

        Only reports completed after the field existed must state it; an older
        report reads as `none`, so its findings keep the route they had.
        """
        return self.scope_revision or "none"

    @property
    def is_security(self) -> bool:
        return self.id.startswith("S")

    @property
    def severity(self) -> str:
        """The severity word the heading leads with, or `""`.

        The heading is `### F1 — High — what is wrong`, so the severity is the
        first segment of the title. A heading that states none answers `""`, and
        every caller treats that as "no severity reason to stop" rather than
        guessing one — a review that omits it is a finding of its own, not a
        reason for this parser to invent a word.
        """
        head = re.split(r"—|--", self.title, maxsplit=1)[0].strip()
        return head if head in _SEVERITY_WORDS else ""

    @property
    def decision_class(self) -> str:
        """The class the review states, defaulting to the one the agent owns.

        An unstated class is `engineering-local` because that is the common
        case and the direction that costs the *reviewer* nothing: a finding whose class
        would have made it the operator's is a finding the review should have
        marked, and a review that marks nothing keeps every ordinary finding in
        the agent's hands, which is what this feature is for.
        """
        return self.klass or lifecycle.AGENT_CLASS

    @property
    def is_simplicity(self) -> bool:
        return self.id.startswith("K")


def finding_blocks(
    text: str, heading: re.Pattern[str], end_at: re.Pattern[str] = re.compile(r"^#")
) -> Iterator[tuple[bool, re.Match[str], list[str]]]:
    """Yield section membership, heading and body in report order.

    A draft without sections can consist of a single finding.
    """
    lines = _outside_fences(text)
    structured = any(line.startswith("## ") for line in lines)
    inside = not structured
    for index, line in enumerate(lines):
        if structured and line.startswith("# "):
            inside = False
        elif line.startswith("## "):
            inside = line[3:].strip().lower() == "findings"
        elif match := heading.match(line):
            end = index + 1
            while end < len(lines) and not end_at.match(lines[end]):
                end += 1
            yield inside, match, lines[index + 1 : end]


def selected_blocks(
    text: str,
    recorded_ids: Iterable[str] | None = None,
    *,
    end_at: re.Pattern[str] = re.compile(r"^#"),
    validate: bool = False,
) -> Iterator[tuple[re.Match[str], list[str]]]:
    """New reports use Findings. A saved ID can predate that convention."""
    wanted = None if recorded_ids is None else set(recorded_ids)
    found = set()
    earlier = []
    for inside, match, body in finding_blocks(text, _FINDING_HEADING, end_at):
        if inside:
            # Validation checks every reported finding, even after a later edit.
            if validate or wanted is None or match[1] in wanted:
                found.add(match[1])
                yield match, body
        elif wanted and match[1] in wanted:
            earlier.append((match, body))
    for match, body in earlier:
        if match[1] not in found:
            yield match, body


def _finding(match: re.Match[str], body: list[str]) -> Finding:
    fields = _read_fields(body)
    return Finding(
        id=match[1],
        title=match[2].strip(),
        attacker=fields.get("attacker", ""),
        impact=fields.get("impact", ""),
        action=fields.get("action", ""),
        proposed=fields.get("proposed", ""),
        klass=fields.get("class", ""),
        scope_revision=fields.get("scope revision", ""),
        prefilter=fields.get("pre-filter", ""),
    )


def read_findings(text: str, recorded_ids: Iterable[str] | None = None) -> list[Finding]:
    return [_finding(match, body) for match, body in selected_blocks(text, recorded_ids)]


def finding_bodies(
    text: str, recorded_ids: Iterable[str] | None = None
) -> dict[str, str]:
    """Keep the first body for each ID, as the decision table does."""
    bodies: dict[str, str] = {}
    for match, body in selected_blocks(text, recorded_ids):
        bodies.setdefault(match[1], "\n".join(body))
    return bodies


#: The listed values of each field `_FIELD` reads.
_FIELD_VALUES: dict[str, tuple[str, ...]] = {
    "attacker": ATTACKERS,
    "impact": IMPACTS,
    "action": ACTIONS,
    "class": STATED_CLASSES,
    "scope revision": SCOPE_REVISIONS,
    "pre-filter": (DEPLOYMENT_STATE,),
}


def _read_fields(lines: list[str]) -> dict[str, str]:
    """Keep the proposed decision verbatim and normalize classified values."""
    fields: dict[str, str] = {}
    for line in lines:
        if line.startswith("#"):
            break
        match = _FIELD.match(line)
        if match:
            name, text = match.group(1).lower(), match.group(2).strip().lower()
            fields[name] = listed_value(text, _FIELD_VALUES[name]) or text
            continue
        proposed = _PROPOSED.match(line)
        if proposed and "proposed" not in fields:
            fields["proposed"] = proposed.group(1).strip()
    return fields


def finding_problems(findings: list[Finding], previous: dict[str, int]) -> list[str]:
    """Ids continuous per feature, and every security finding classified.

    `previous` is the highest `F`, `S`, and `K` number the feature has already
    used. A gap or a repeat makes a finding uncitable: the review report, the
    decision table, and the resolve pass all address it by this id alone.

    A `K` finding carries an ordinary severity word and an ordinary finding decision, so it
    is never asked for the three security fields.

    Every finding of every kind states a proposed decision, because the
    resolve cycle starts from it: a finding that arrives without one makes the
    agent invent a proposal at the moment the user is being asked to confirm
    it, which is the one moment a proposal must already be on the record.

    A security action equals its matrix cell, except that a finding stating
    `Pre-filter: deployment-state` takes the pre-filter's `track-with-trigger`.
    """
    problems: list[str] = []
    maximum = {letter: previous.get(letter, 0) for letter in lifecycle.FINDING_LETTERS}
    for finding in findings:
        letter, number = finding.id[0], int(finding.id[1:])
        if number != maximum[letter] + 1:
            problems.append(
                f"{finding.id} is out of order: the next {letter} id is "
                f"{letter}{maximum[letter] + 1}"
            )
        maximum[letter] = max(maximum[letter], number)
        if not finding.title:
            problems.append(f"{finding.id} states no title")
        if not finding.proposed:
            problems.append(
                f"{finding.id} states no proposed decision: add a "
                "'- Proposed decision: …' line under its heading"
            )
        if finding.klass and finding.klass not in STATED_CLASSES:
            problems.append(
                f"{finding.id} states class {finding.klass!r}, which is not one of "
                f"{STATED_CLASSES}: the finding decisions route by this word, so a misspelt "
                "one keeps the finding in the agent's hands"
            )
        if not finding.is_security:
            if not finding.severity:
                problems.append(
                    f"{finding.id} states no severity word: its heading is "
                    f"`### {finding.id} — <{'|'.join(SEVERITY_WORDS)}> — <title>`, "
                    "and the finding decisions route by that word"
                )
            continue
        missing = [
            name
            for name, value in (
                ("attacker", finding.attacker),
                ("impact", finding.impact),
                ("action", finding.action),
            )
            if not value
        ]
        if missing:
            problems.append(
                f"{finding.id} is a security finding missing {missing}: it carries "
                "no classification to block on"
            )
            continue
        try:
            expected = classify(finding.attacker, finding.impact)
        except ValueError as error:
            problems.append(f"{finding.id}: {error}")
            continue
        if finding.prefilter and finding.prefilter != DEPLOYMENT_STATE:
            problems.append(
                f"{finding.id} states pre-filter {finding.prefilter!r}; the only "
                f"pre-filter a finding states is {DEPLOYMENT_STATE!r}, because the "
                "others produce no finding"
            )
        elif finding.prefilter:
            # The standard permits this outcome in place of the cell: the exploit
            # needs the production environment, which does not exist yet. The
            # field names the reason, so a lowered action without it still fails.
            if finding.action != "track-with-trigger":
                problems.append(
                    f"{finding.id} states the {DEPLOYMENT_STATE} pre-filter with "
                    f"action {finding.action!r}; that pre-filter gives "
                    "'track-with-trigger' with the trigger 'before the first "
                    "production deployment'"
                )
        elif finding.action != expected:
            problems.append(
                f"{finding.id} states action {finding.action!r} but "
                f"{finding.attacker} x {finding.impact} is {expected!r}; an agent "
                "never lowers a finding below its cell"
            )
    return problems


def previous_findings(state: dict[str, Any]) -> dict[str, int]:
    """The highest `F`, `S`, and `K` number this feature has already used."""
    maximum = {letter: 0 for letter in lifecycle.FINDING_LETTERS}
    for entry in state.get("history") or []:
        if not isinstance(entry, dict):
            continue
        for finding in entry.get("findings") or []:
            text = str(finding)
            if text[:1] in maximum and text[1:].isdigit():
                maximum[text[0]] = max(maximum[text[0]], int(text[1:]))
    return maximum


# --- reviews ---------------------------------------------------------------------

#: The heading of the section that states the simplicity criteria's outcome.
SIMPLICITY_SECTION = "Simplicity result"

#: The heading of the result section itself, and not a line that merely
#: contains the words: `## Simplicity result`, or the numbered form
#: `## 9. Simplicity result`, at any heading level. A finding titled after the
#: section once answered for it — the parser read the finding's first line as
#: the result — and an example of the section inside a code fence answered
#: before the real one did.
_SECTION_HEADING = re.compile(
    rf"^#{{1,6}}\s+(?:\d+\.\s+)?{re.escape(SIMPLICITY_SECTION)}\s*$"
)
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")

#: The first non-empty line of that section, when it states a result as
#: `Result: <pass|fail>`. The emphasis markers around the line are stripped
#: first, and the value is read as the listed value it starts with.
_RESULT_LINE = re.compile(r"^Result\s*:\s*(.*)$", re.IGNORECASE)


def _outside_fences(text: str) -> list[str]:
    """The document's lines with every fenced line blanked, indexes kept."""
    lines: list[str] = []
    fence = ""
    for line in text.splitlines():
        match = _FENCE.match(line)
        if not fence:
            fence = match[1] if match else ""
            lines.append("" if fence else line)
            continue
        lines.append("")
        # Inner examples can use shorter or different markers. Only a bare
        # matching fence at least as long as the opener ends this block.
        if (
            match
            and match[1][0] == fence[0]
            and len(match[1]) >= len(fence)
            and not line[match.end() :].strip()
        ):
            fence = ""
    return lines


#: The sections the close worker writes in a retrospective, in the order the
#: completion comment shows them; the two sections `./adlc retrospective`
#: computes follow them.
_WRITTEN_SECTIONS: tuple[str, ...] = ("summary", "problems", "follow-ups")


def _retrospective_sections(text: str) -> dict[str, list[str]]:
    """The lines of each written section of a retrospective by its folded
    heading name; `{}` when it has no summary.

    A section is found by its level-two heading text, outside fenced blocks,
    in any letter case; it runs to the next level-two heading. The first
    section of each name counts.
    """
    lines = text.splitlines()
    visible = _outside_fences(text)
    headings = [i for i, line in enumerate(visible) if line.startswith("## ")]
    spans: dict[str, tuple[int, int]] = {}
    for position, start in enumerate(headings):
        end = headings[position + 1] if position + 1 < len(headings) else len(lines)
        spans.setdefault(visible[start][3:].strip().casefold(), (start, end))
    if "summary" not in spans:
        return {}
    return {
        name: lines[slice(*spans[name])] for name in _WRITTEN_SECTIONS if name in spans
    }


def retrospective_written_sections(text: str) -> list[str]:
    """The lines of the summary, the problems, and the follow-ups of a
    retrospective, in that order whatever their order in the document; `[]`
    when it has no summary.

    A missing problems or follow-ups section is not an error. The close
    completion and the completion comment both read a document through this
    function, so they cannot disagree about it.
    """
    return [line for lines in _retrospective_sections(text).values() for line in lines]


#: The issue key that a filed follow-up item names, as `task evidence` accepts it.
_FOLLOW_UP_KEY = re.compile(r"\bissue:\s*[A-Z][A-Z0-9]{0,9}-[0-9]{1,9}\b")
_NUMBERED_ITEM = re.compile(r"\s*[0-9]+\.\s")


def retrospective_unfiled_follow_ups(text: str) -> list[str]:
    """The first line of each numbered follow-up item that names no filed
    issue as `issue: <KEY>`; `[]` for "None." or a missing section.

    An item runs to the next numbered item, so a key on a continuation line
    counts. The close completion refuses a retrospective with any, because a
    follow-up that was proposed and never filed is a silent omission.
    """
    items: list[list[str]] = []
    for line in _retrospective_sections(text).get("follow-ups", [])[1:]:
        if _NUMBERED_ITEM.match(line):
            items.append([line.strip()])
        elif items:
            items[-1].append(line.strip())
    return [item[0] for item in items if not _FOLLOW_UP_KEY.search(" ".join(item))]


def simplicity_sections(text: str) -> list[list[str]]:
    """The body lines of every exact result section, fenced text excluded."""
    lines = _outside_fences(text)
    sections: list[list[str]] = []
    for index, line in enumerate(lines):
        if not _SECTION_HEADING.match(line):
            continue
        body: list[str] = []
        for candidate in lines[index + 1 :]:
            if candidate.startswith("#"):
                break
            body.append(candidate)
        sections.append(body)
    return sections


def _stated_result(text: str) -> str | None:
    """The text after `Result:` on the first line of the first result section,
    or `None` when the report states no result."""
    for body in simplicity_sections(text)[:1]:
        for candidate in body:
            if not candidate.strip():
                continue
            match = _RESULT_LINE.match(candidate.strip().strip("*_").strip())
            return match.group(1) if match else None
    return None


def simplicity_named(text: str, findings: list[Finding]) -> list[str]:
    """The `K` findings that make the simplicity assessment fail: the report's
    new ones and its blocking earlier finding checks."""
    return [f.id for f in findings if f.is_simplicity] + [
        row[0]
        for row in closure_rows(text)
        if listed_value(row[5], BLOCKS_ANSWERS) == "yes" and row[0].startswith("K")
    ]


def derived_simplicity(text: str, findings: list[Finding]) -> str:
    """`fail` when the report names a `K` finding, else `pass`.

    The fact has one owner, the findings. The completion records this value,
    and the verdict guard reads it, so a report with a `K` finding and no
    result section cannot be approved.
    """
    return "fail" if simplicity_named(text, findings) else "pass"


#: The heading a resolve pass writes when the user has confirmed the
#: finding decisions. Without it the pass would record `all-closed` while the
#: review report still shows only the reviewer's proposals.
CONFIRMED_HEADING = "## Confirmed finding decisions"

#: One unescaped pipe delimiter in a Markdown table row, and one cell body that
#: may contain `\|` without ever treating an escaped pipe as a delimiter.
_PIPE = r"(?<!\\)\|"
_CELL = r"(?:\\\||\\(?!\|)|[^|\\\n])*"
_UNESCAPED_PIPE = re.compile(_PIPE)

#: One row of the confirmed-decisions table: the finding id, then the decision
#: and the decider. The trailing pipe is captured because a row that ends after
#: the decision cell states no decider at all, and that is a different record
#: from a row whose decider cell is blank.
_DECISION_ROW = re.compile(
    rf"{_PIPE}\s*[*_`]*([{''.join(lifecycle.FINDING_LETTERS)}]\d+)(?![A-Za-z0-9-]){_CELL}"
    rf"{_PIPE}({_CELL}){_PIPE}({_CELL})({_PIPE})?"
)


def table_cells(line: str) -> list[str]:
    """Split one Markdown table row on unescaped `|` and unescape `\\|` in each cell."""
    parts = _UNESCAPED_PIPE.split(line.strip())
    if parts and parts[0] == "":
        parts.pop(0)
    if parts and parts[-1] == "":
        parts.pop()
    return [part.replace(r"\|", "|").strip() for part in parts]


@dataclass(frozen=True)
class FindingDecision:
    """What one confirmed-decisions row says about one finding."""

    decision: str
    #: `user`, `default`, or the empty string when the row states no listed
    #: decider.
    decided_by: str
    #: The text of the decider cell, because a cited decision id may stand there.
    decider_cell: str = ""

    @property
    def cells(self) -> str:
        """Both cells, where a cited `D<n>` may stand."""
        return f"{self.decision} {self.decider_cell}"


def finding_decision_rows(text: str) -> dict[str, FindingDecision]:
    """Every confirmed-decisions row, by finding id, first occurrence winning.

    One reader serves the resolve-pass validator and the rejected-finding rate.
    A second parser would answer differently the first time one of them was
    edited, and the disagreement would appear as a rate that counts a decision
    the validator refuses, or refuses one the rate counted.

    `text` is the confirmed-decisions section, not the whole report: the caller
    splits it, because a proposed decision written elsewhere in the report is
    not a confirmed one.
    """
    rows: dict[str, FindingDecision] = {}
    for match in _DECISION_ROW.finditer(text):
        identifier = match.group(1)
        if identifier in rows:
            continue
        decider = match.group(3).replace(r"\|", "|").strip() if match.group(4) else ""
        canonical = listed_value(decider, (*DECIDERS, "agent"))
        rows[identifier] = FindingDecision(
            decision=match.group(2).replace(r"\|", "|").strip(),
            decided_by="default" if canonical == "agent" else canonical,
            decider_cell=decider,
        )
    return rows


def section_problems(root: Path, path: str) -> list[str]:
    """The refusal for a review report that does not exist.

    It can run on a review already in history without refusing it: it asks
    nothing about the feature's finding numbering, which depends on where in
    the history the review sits.
    """
    if not (root / path).is_file():
        return [f"the review report {path} does not exist"]
    return []


def review_sections(text: str) -> dict[str, list[str]]:
    """Read report sections outside fenced examples."""
    sections: dict[str, list[str]] = {}
    heading = ""
    fence = ""
    for line in text.splitlines():
        match = _FENCE.match(line)
        if match:
            fence = "" if fence else match[1][0]
        if fence or match:
            continue
        if line.startswith("## "):
            heading = line[3:].strip()
            sections.setdefault(heading, [])
        else:
            sections.setdefault(heading, []).append(line)
    return sections


def review_table(lines: list[str], columns: int) -> list[list[str]]:
    """Read the explicit contract tables; prose remains the reviewer's evidence."""
    rows = []
    for line in lines:
        if line.startswith("|"):
            cells = table_cells(line)
            if len(cells) == columns and not all(
                re.fullmatch(r"[-: ]+", c) for c in cells
            ):
                rows.append(cells)
    return rows[1:]


def closure_rows(text: str) -> list[list[str]]:
    return [
        row
        for row in review_table(
            review_sections(text).get("Earlier finding checks", []), 7
        )
        if row[0] != "<original ID>"
    ]


#: What an earlier finding check may conclude, and whether the finding blocks.
CLOSURE_RESULTS: tuple[str, ...] = (
    "verified-fix",
    "retained-decision",
    "remaining-defect",
)
BLOCKS_ANSWERS: tuple[str, ...] = ("yes", "no")
#: Why a finding returns to a scope that an earlier round reviewed.
REPEAT_BASES: tuple[str, ...] = (
    "required-result",
    "repair-regression",
    "new-requirement",
)


def closure_findings(text: str) -> list[str]:
    return [
        row[0]
        for row in closure_rows(text)
        if listed_value(row[5], BLOCKS_ANSWERS) == "yes"
        or listed_value(row[3], CLOSURE_RESULTS) == "remaining-defect"
    ]


def entry_findings(entry: dict[str, Any], text: str) -> list[Finding]:
    if "finding_records" in entry:
        return [
            Finding(
                id=row["id"],
                title=(f"{row['severity']} — " if row.get("severity") else "") + row["title"],
                attacker=row.get("attacker", ""), impact=row.get("impact", ""),
                action=row.get("action", ""), proposed=row.get("proposed", ""),
                klass=row.get("class", ""), scope_revision=row.get("scope_revision", ""),
                prefilter=row.get("prefilter", ""),
            )
            for row in entry["finding_records"]
        ]
    return read_findings(text, entry.get("findings"))


def review_findings(
    root: Path, record: dict[str, Any], entry: dict[str, Any]
) -> list[Finding]:
    """Read original classifications for failed checks without inventing new IDs."""

    def read(path: str, source: dict[str, Any]) -> list[Finding]:
        if "finding_records" in source:
            return entry_findings(source, "")
        try:
            text = (root / path).read_text() if path else ""
        except (OSError, UnicodeError):
            return []
        return entry_findings(source, text)

    path = str(entry.get("review") or "")
    history = [e for e in record.get("history") or [] if isinstance(e, dict)]
    own_source = (
        entry
        if "finding_records" in entry
        else next((e for e in history if e.get("review") == path), entry)
    )
    found = read(path, own_source)
    wanted = set(entry.get("closure_findings") or [])
    if not wanted:
        return found
    before = entry.get("seq", own_source.get("seq"))
    for earlier in reversed(history):
        if before is not None and earlier.get("seq", 0) >= before:
            continue
        source_path = earlier.get("review")
        if not source_path or source_path == path:
            continue
        ids = wanted.intersection(earlier.get("findings") or [])
        if ids:
            found.extend(f for f in read(source_path, earlier) if f.id in ids)
            wanted -= ids
            if not wanted:
                break
    return found


def review_closure_problems(
    root: Path,
    path: str,
    record: dict[str, Any],
    stage: str,
    phases: tuple[str, ...],
    verdict: str,
    *,
    before_seq: int | None = None,
    recorded_closures: list[str] | None = None,
    recorded_simplicity: str | None = None,
    recorded_findings: Iterable[str] | None = None,
) -> list[str]:
    """Check stated review relationships, without judging the defect's truth.

    Only new completions and entries with closure_findings use this contract.
    History is bounded at the reviewed entry so later repairs cannot change it.
    """
    from adlc import stops

    text = (root / path).read_text()
    sections = review_sections(text)
    problems: list[str] = []
    context = workflow_rules.review_context(
        record, stage, phases, before_seq=before_seq
    )
    previous = {
        f for e in context.previous for f in workflow_rules.unresolved_findings(e)
    }
    earlier_reviews = sorted(
        (
            e
            for e in record.get("history") or []
            if isinstance(e, dict)
            and type(e.get("seq")) is int
            and (before_seq is None or e["seq"] < before_seq)
            and e.get("stage") in workflow_rules.REVIEW_STAGES
        ),
        key=lambda e: e["seq"],
    )
    origins = {
        f: e
        for e in earlier_reviews
        for f in e.get("findings") or []
    }
    rows = closure_rows(text)
    ids = [r[0] for r in rows]
    if len(set(ids)) != len(ids):
        problems.append("earlier finding checks repeat an ID")
    if previous - set(ids):
        problems.append(
            f"earlier finding checks omit preceding-round IDs {sorted(previous - set(ids))}"
        )
    for identifier, _, _, result_cell, evidence, blocks_cell, _ in rows:
        result = listed_value(result_cell, CLOSURE_RESULTS)
        blocks = listed_value(blocks_cell, BLOCKS_ANSWERS)
        origin = origins.get(identifier)
        if not origin:
            problems.append(f"{identifier}: unknown original finding")
            continue
        try:
            original_findings = {
                f.id: f for f in review_findings(root, record, origin)
            }
        except (OSError, UnicodeError):
            problems.append(f"{identifier}: original report is unreadable")
            continue
        if identifier not in original_findings:
            problems.append(
                f"{identifier}: original report no longer defines this finding"
            )
            continue
        prior_decision = ""
        for earlier in earlier_reviews:
            if identifier not in workflow_rules.unresolved_findings(earlier):
                continue
            if before_seq is not None:
                resolutions = [
                    r["seq"]
                    for r in earlier.get("resolution") or []
                    if isinstance(r, dict) and type(r.get("seq")) is int
                ]
                if resolutions and min(resolutions) >= before_seq:
                    continue
            source = root / str(earlier.get("review") or "")
            if source.is_file():
                source_text = source.read_text()
                if CONFIRMED_HEADING in source_text:
                    decisions = finding_decision_rows(
                        source_text.split(CONFIRMED_HEADING, 1)[1]
                    )
                    if identifier in decisions:
                        prior_decision = decisions[identifier].decision
        if not result or not blocks or not evidence:
            problems.append(
                f"{identifier}: needs an explicit result, evidence and yes/no blocking status"
            )
        security_non_act = (
            stage in {"plan-security-review", "code-security-review"}
            and original_findings[identifier].action != "act"
        )
        if (result == "remaining-defect" and blocks != "yes" and not security_non_act) or (
            result != "remaining-defect" and blocks == "yes"
        ):
            problems.append(
                f"{identifier}: remaining defects block; verified or retained closures do not"
            )
        if result == "verified-fix" and stops.is_deferred_or_rejected(prior_decision):
            problems.append(
                f"{identifier}: a non-fix decision must be retained, not called a verified fix"
            )
    failed = closure_findings(text)
    if recorded_closures is not None and failed != recorded_closures:
        problems.append(
            "closure_findings differs from the report's blocking closure checks"
        )
    findings = []
    bodies = {}
    for match, body in selected_blocks(text, recorded_findings, validate=True):
        findings.append(_finding(match, body))
        bodies.setdefault(match[1], "\n".join(body))
    if recorded_simplicity is not None:
        expected_simplicity = derived_simplicity(text, findings)
        if recorded_simplicity != expected_simplicity:
            problems.append(
                f"simplicity {recorded_simplicity!r} differs from derived {expected_simplicity!r}"
            )
    for finding in findings:
        # These explicit fields bind repeat findings to a scope and a concrete
        # obligation. The reviewer, not a keyword classifier, judges the proof.
        block = bodies.get(finding.id, "")
        fields = dict(re.findall(r"^- (Scope|Basis|Evidence): (.+)$", block, re.M))
        # A review of one scope needs no `Scope:` line: the scope is known.
        reviewed = (
            next(iter(context.rounds))
            if len(context.rounds) == 1
            else listed_value(fields.get("Scope", ""), tuple(context.rounds))
        )
        if not reviewed:
            problems.append(f"{finding.id}: state a reviewed Scope")
        elif context.rounds[reviewed] > 1:
            if not listed_value(
                fields.get("Basis", ""), REPEAT_BASES
            ) or not fields.get("Evidence", "").rstrip("."):
                problems.append(
                    f"{finding.id}: repeat scope needs Basis and concrete requirement/counterexample or repair Evidence"
                )
    rejection = {
        "spec-review": {"reject"},
        "plan-review": {"reject"},
        "code-review": {"do not ship"},
        "plan-security-review": {"rework required"},
        "code-security-review": {"must-fix", "do-not-ship"},
    }
    allowed = {
        "spec-review": {"approve", "approve with changes", "reject"},
        "plan-review": {"approve", "approve with changes", "reject"},
        "code-review": {"ship", "ship with fixes", "do not ship"},
        "plan-security-review": {"security-approved", "rework required"},
        "code-security-review": {"security-approved", "must-fix", "do-not-ship"},
    }
    if verdict not in allowed.get(stage, set()):
        problems.append(
            f"{stage} verdict must be one of {sorted(allowed.get(stage, set()))}"
        )
    failed_requires_rejection = bool(failed)
    if stage in {"plan-security-review", "code-security-review"}:
        originals = review_findings(
            root,
            record,
            {
                "review": path,
                "closure_findings": failed,
                "seq": before_seq or float("inf"),
            },
        )
        failed_requires_rejection = any(
            f.id in failed and f.action == "act" for f in originals
        )
        if verdict in rejection[stage] and not any(
            f.action == "act" for f in originals
        ):
            problems.append(
                "a blocking security verdict needs an act finding or failed act closure"
            )
    verdict_lines = [line for line in sections.get("Verdict", []) if line.strip()]
    if verdict_lines and (
        listed_value(verdict_lines[0], allowed.get(stage, ())) != verdict
    ):
        problems.append(
            f"report verdict must agree with completion verdict {verdict!r}"
        )
    if failed_requires_rejection and verdict not in rejection.get(stage, set()):
        problems.append("a failed required-result closure requires a blocking verdict")
    if any(f.action == "act" for f in findings) and verdict not in rejection.get(
        stage, set()
    ):
        problems.append("a required security action requires a blocking verdict")
    if verdict in rejection.get(stage, set()) and not (failed or findings):
        problems.append("notes alone cannot justify a blocking verdict")
    problems += simplicity_problems(text, findings)
    if derived_simplicity(text, findings) == "fail" and verdict in {"approve", "ship"}:
        problems.append("failed simplicity prevents approve or ship")
    return [f"{path}: {p}" for p in problems]


def review_problems(
    root: Path, path: str, previous: dict[str, int], *, simplicity: bool = True
) -> list[str]:
    """Everything that stops this review report from being recorded.

    `previous` is the feature's highest `F`, `S`, and `K` number *before* this
    review,
    so this runs at the moment the entry is written and not afterwards, when the
    review's own ids are already in the history it would compare against.
    """
    problems = section_problems(root, path)
    if problems and not (root / path).is_file():
        return problems
    text = (root / path).read_text(encoding="utf-8")
    findings = read_findings(text)
    problems += [
        f"{path}: {problem}" for problem in finding_problems(findings, previous)
    ]
    if simplicity:
        problems += [
            f"{path}: {problem}" for problem in simplicity_problems(text, findings)
        ]
    return problems


def simplicity_problems(text: str, findings: list[Finding]) -> list[str]:
    """A stated simplicity result is a listed value and agrees with the ids.

    A report that states none is recorded with the result that
    `derived_simplicity` gives, so an absent section, a repeated section, and a
    section without a `Result:` line refuse nothing.
    A recorded review is never re-checked here: `validate` reads what the
    record already holds, and a rule applied afterwards would refuse a review
    that was true when it was written.
    """
    stated = _stated_result(text)
    if stated is None:
        return []
    result = listed_value(stated, lifecycle.SIMPLICITY_RESULTS)
    named = simplicity_named(text, findings)
    if not result:
        return [
            f"the {SIMPLICITY_SECTION} section states `Result: {stated.strip()}`, "
            f"which starts with none of {list(lifecycle.SIMPLICITY_RESULTS)}"
        ]
    if result == "fail" and not named:
        return [
            "the result is `fail` and the review names no `K<n>` finding: a "
            "failure nobody can cite closes nothing"
        ]
    if result == "pass" and named:
        return [
            f"the result is `pass` and the review names {named}: a simplicity "
            "finding means the simplicity assessment failed"
        ]
    return []


#: The section in which a critic answers the three request questions.
REQUEST_CHECK = "Request check"
#: The answers `Meets the request:` may state.
REQUEST_ANSWERS: tuple[str, ...] = ("yes", "partly", "no")


def request_check_problems(
    text: str, findings: list[Finding], stage: str, verdict: str
) -> list[str]:
    """The critic's three request answers, and every finding's scope revision.

    Nothing after `spec-review` compared the result with the request, so the
    operator found each missed goal only at acceptance; and a finding that
    stated no relation to the request kept every added limit with the agent.
    Only a new completion runs this check: `validate` re-reads stored reports,
    and every report written before the section existed would fail it.
    """
    problems = [
        f"{finding.id} states "
        + (
            f"scope revision {finding.scope_revision!r}"
            if finding.scope_revision
            else "no scope revision"
        )
        + f": add '- Scope revision: <{'|'.join(SCOPE_REVISIONS)}>' under its "
        "heading, because an addition or a wrong requirement is the operator's "
        "decision"
        for finding in findings
        if finding.scope_revision not in SCOPE_REVISIONS
    ]
    if stage not in workflow_rules.CRITIC_STAGES:
        return problems
    heading = f"## {REQUEST_CHECK}"
    count = sum(line.strip() == heading for line in _outside_fences(text))
    if count != 1:
        return [
            *problems,
            f"needs one `{heading}` section outside a code fence, found {count}: "
            "it answers whether the result meets the request, which defects "
            "exist, and what can be removed",
        ]
    body = review_sections(text).get(REQUEST_CHECK, [])

    def answer(label: str, hint: str) -> str:
        values = [
            line.removeprefix(label).strip() for line in body if line.startswith(label)
        ]
        if len(values) != 1 or not values[0]:
            problems.append(
                f"the {REQUEST_CHECK} section needs one `{label} {hint}` line"
            )
            return ""
        return values[0]

    stated = answer("Meets the request:", "|".join(REQUEST_ANSWERS))
    answer("Defects:", "<finding IDs and what is wrong, or none>")
    answer("Can be removed:", "<what the object can lose, or nothing>")
    meets = listed_value(stated, REQUEST_ANSWERS)
    if stated and not meets:
        problems.append(
            f"`Meets the request: {stated.rstrip('.').strip().lower()}` is not one "
            f"of {list(REQUEST_ANSWERS)}"
        )
    elif meets in ("partly", "no"):
        if not findings and not closure_findings(text):
            problems.append(
                f"`Meets the request: {meets}` needs a finding, or a blocking "
                "earlier finding check, that names the gap"
            )
        if verdict in ("approve", "ship"):
            problems.append(
                f"`Meets the request: {meets}` prevents the verdict {verdict!r}"
            )
    return problems


def resolution_problems(
    root: Path,
    path: str,
    findings: list[str],
    workflow: Any = None,
    *,
    record: dict[str, Any] | None = None,
    review_stage: str = "",
) -> list[str]:
    """A resolve pass records how each finding was disposed, and by whom.

    Every finding needs a nonempty decision and a known decider. A default is
    legal only where the effective workflow permits it. A finding that
    `bound_question_class` names also needs its bound question answer, because
    report-only attribution does not prove that the operator answered it. The
    brief uses the same predicate so its instructions match this check.
    """
    file = root / path
    if not file.is_file():
        return [f"the review report {path} does not exist"]
    text = file.read_text(encoding="utf-8")
    problems: list[str] = []
    if CONFIRMED_HEADING not in text:
        problems.append(
            f"{path} has no '{CONFIRMED_HEADING}' section: a pass records the "
            "finding decisions the user confirmed, not the reviewer's proposals"
        )
        return problems
    rows = finding_decision_rows(text.split(CONFIRMED_HEADING, 1)[1])
    own_entry = next(
        (
            e
            for e in (record or {}).get("history") or []
            if isinstance(e, dict) and e.get("review") == path
        ),
        None,
    )
    stated = {
        finding.id: finding
        for finding in review_findings(
            root,
            record or {},
            own_entry
            if own_entry is not None
            else {"review": path, "findings": list(findings)},
        )
    }
    missing: list[str] = []
    empty: list[str] = []
    unattributed: list[str] = []
    undecided: list[str] = []
    unanswered: dict[str, list[str]] = {}
    closure_ids = {
        f
        for entry in (record or {}).get("history") or []
        if entry.get("review") == path
        for f in entry.get("closure_findings") or []
    }
    missing_classifications = sorted((set(findings) | closure_ids) - set(stated))
    if missing_classifications:
        problems.append(
            f"{path}: cannot read original classifications for {missing_classifications}"
        )
    for finding in findings:
        row = rows.get(finding)
        if row is None:
            missing.append(finding)
            continue
        if not row.decision:
            empty.append(finding)
            continue
        if row.decided_by not in DECIDERS:
            unattributed.append(finding)
            continue
        klass = bound_question_class(record or {}, review_stage, stated.get(finding))
        if klass:
            if row.decided_by != "user" or not _has_bound_answer(
                record or {}, path, finding, row.cells, klass
            ):
                unanswered.setdefault(klass, []).append(finding)
            continue
        if row.decided_by == "default" and must_be_confirmed(
            workflow, stated.get(finding), row.decision
        ):
            undecided.append(finding)
    if missing:
        problems.append(
            f"{path} confirms no decision for {missing}. "
            "A row starts with the finding id, as in the finding heading."
        )
    if empty:
        # The cell is what a later reader acts on; an empty one records that
        # the user confirmed nothing.
        problems.append(f"{path} confirms an empty decision for {empty}")
    if unattributed:
        # A row that names no decider could be either the user's confirmation
        # or the agent's own proposal, and the workflow check below cannot run
        # on a word it does not know. Only a new pass is checked here, so a
        # historical table is never rewritten to satisfy this.
        problems.append(
            f"{path} records {unattributed} with no `user` or `default` decider: "
            "a row states who decided it, so the workflow can check whether the "
            "operator had to"
        )
    if undecided:
        problems.append(
            f"{path} records {undecided} as decided by default, which the stop "
            "workflow says the operator confirms"
        )
    for klass, identifiers in unanswered.items():
        problems.append(
            f"{path} needs a substantive {klass} question answer for "
            f"{identifiers}: cite its user decision ID in the report's "
            "decision cell; the answer must name this review and finding"
        )
    return problems


def bound_question_class(
    record: dict[str, Any], review_stage: str, finding: Finding | None
) -> str:
    """The class of the operator's bound question for this finding, or `""`.

    These findings are the operator's at every stops entry, `no-stops`
    included, because the decision is not the agent's:

    - an amended specification's `product` finding in `spec-review`, because
      authoritative product behaviour stays the operator's (`product`);
    - an `addition`, because reviews added limits and guards that no request
      contained and resolve applied them by default (`product` for an `F` or
      `K` finding; `security` for an `S` finding, whose "do not add" answer is
      the user's written acceptance of the residual risk);
    - a `wrong-requirement`, because only the operator changes the approved
      scope (`product`).
    """
    if finding is None:
        return ""
    if finding.revision == "addition":
        return "security" if finding.is_security else "product"
    if finding.revision == "wrong-requirement":
        return "product"
    amended = (
        record.get("spec_amendments")
        and review_stage == "spec-review"
        and not finding.is_security
        and finding.decision_class == "product"
    )
    return "product" if amended else ""


def _same_decision_scope(record: dict[str, Any], review: str, source: str, finding: str) -> bool:
    if review == source:
        return True
    if record.get("execution_mode") != "lead":
        return False
    entries = {e["review"]: e for e in record.get("history", []) if e.get("review")}
    if source not in entries or review not in entries:
        return False
    from adlc import stops

    def scope(entry: dict[str, Any], stated: str) -> str:
        if stated:
            return stated
        phases = entry.get("phases") or []
        if phases:
            return phases[0] if len(phases) == 1 else ""
        return stops.flow().object_of(entry["stage"])

    original = next(((e, r) for e in entries.values() for r in e.get("finding_records", [])
                     if r["id"] == finding), None)
    if not original:
        return False
    origin_entry, origin = original
    expected = scope(origin_entry, origin.get("scope", ""))
    for path in (source, review):
        entry = entries[path]
        if finding not in workflow_rules.unresolved_findings(entry):
            return False
        stated = next((r for r in entry.get("finding_records", []) if r["id"] == finding), None)
        if stated and (scope(entry, stated.get("scope", "")) != expected or any(
            stated.get(k) != origin.get(k) for k in ("scope_revision", "class")
        )):
            return False
        closure = entry.get("closure_scopes", {}).get(finding)
        if closure and closure != expected:
            return False
    return set(entries[review].get("phases", ())) <= set(entries[source].get("phases", ()))


def reusable_answer(record: dict[str, Any], review: str, finding: str, klass: str) -> str:
    for d in reversed(record.get("decisions") or []):
        if d.get("review") and _has_bound_answer({**record, "decisions": [d]}, review, finding, d["id"], klass):
            return d["id"]
    return ""


def _matches_finding_question(subject: str, finding: str, review: str) -> bool:
    expected = f"Decision for {finding} in {review}"
    return subject == expected or subject.startswith(f"{expected}:")


def _has_bound_answer(
    record: dict[str, Any], review: str, finding: str, cells: str, klass: str
) -> bool:
    """A report's attribution alone cannot prove that an open question was answered.

    `cells` is the decision and the decider cell of the row (`FindingDecision.cells`):
    the cited `D<n>` may stand in either.
    """
    cited = set(re.findall(r"\bD[1-9][0-9]*\b", cells))
    open_ids = {q.get("id") for q in record.get("open_questions") or []}
    for decision in record.get("decisions") or []:
        question = re.fullmatch(
            r"\[(Q[1-9][0-9]*)\] (.+)",
            str(decision.get("question") or ""),
            re.DOTALL,
        )
        if (
            decision.get("id") in cited
            and decision.get("class") == klass
            and decision.get("decided_by") == "user"
            and _same_decision_scope(record, review, decision.get("review", ""), finding)
            and question
            and question[1] not in open_ids
            and _matches_finding_question(
                question[2], finding, str(decision.get("review") or "")
            )
            and str(decision.get("decision") or "").strip().lower()
            not in ("", "explain")
        ):
            return True
    return False


#: Canonical attribution values; the report reader normalizes `agent` to `default`.
DECIDERS: tuple[str, ...] = ("user", "default")


def must_be_confirmed(workflow: Any, finding: Finding | None, decision: str) -> bool:
    """Whether this finding's decision was the operator's to confirm.

    Two callers read this: the resolve-pass validator, for a `default` row, and
    the decision writer, for a `user` decision of the agent's own class — a
    High local finding is the operator's by severity, and the writer would
    otherwise refuse the one record the finding-decisions stop exists to produce.

    A security finding is the standard's, not the workflow's: executing its
    classified action needs no acceptance, and lowering it needs the user's
    written one, so a `default` row is legal exactly when it carries the action
    the review classified.
    """
    if workflow is None or finding is None:
        return False
    if finding.is_security:
        return bool(finding.action) and finding.action not in decision.lower()
    return workflow.finding_decisions.asks(
        severity=finding.severity,
        klass=finding.decision_class,
        decision=decision,
    )


def review_path(
    state: dict[str, Any],
    slug: str,
    stage: str,
    phases: tuple[str, ...],
    *,
    workspace_prefix: str = "",
) -> str:
    """The review report path the next review of `stage` writes.

    One workspace holds every review of a feature, and lifecycle validation
    refuses two reviews on one path, so a repeat needs a name of its own. The
    first review takes the plain name. A repeat that covers phases takes the
    first phase it covers, which tells a reader what it reviewed; any other
    repeat takes a counter, which tells a reader only that it is the n-th.
    """
    used = {
        str(entry.get("review") or "")
        for entry in state.get("history") or []
        if isinstance(entry, dict)
        and entry.get("stage") in workflow_rules.REVIEW_STAGES
    }
    if not workspace_prefix.rstrip("/"):
        from adlc import workspace

        prefix = f"{workspace.FEATURES_DIR.as_posix()}/{slug}"
    else:
        prefix = workspace_prefix.rstrip("/")
    base = f"{prefix}/{stage}"
    if f"{base}.md" not in used:
        return f"{base}.md"
    if phases and f"{base}-{phases[0]}.md" not in used:
        return f"{base}-{phases[0]}.md"
    counter = 2
    while f"{base}-{counter}.md" in used:
        counter += 1
    return f"{base}-{counter}.md"


# --- plans -----------------------------------------------------------------------

#: A phase heading has one exact Markdown shape. `PHASE_ID` remains the only
#: identifier grammar; this expression owns only the surrounding syntax.
_PHASE_HEADING = re.compile(r"^## (?P<phase>\S+) — (?P<title>\S(?:.*\S)?)$")
_PHASE_LIKE_HEADING = re.compile(r"^#{1,6}\s+ph[0-9]")

#: What every phase of a plan states, each read by `implement` and the code
#: review: what changes, which files, and which behavior checks. Migrations,
#: rollback, the wire, the console, the acceptance tier, and security are
#: stated once for the feature, and in a phase only where it changes them:
#: eight sections per phase made half of one 87 KB plan text no later stage
#: read. A heading matches by its words, so `### Tests and automated checks`
#: of an earlier plan still states `### Tests`.
PHASE_SECTIONS: tuple[str, ...] = (
    "### Scope",
    "### Files",
    "### Tests",
)


#: The line that states a phase's estimate as the first line of its body:
#: agent working time in whole minutes or whole hours. The freeze parses it
#: once into the inventory as minutes and nothing reads plan prose again, so
#: the line accepts the spellings a plan author writes by hand, such as
#: `Estimate: 45 min`, `**Estimate:** 1 h.`, and `estimate: 2 hours`: each
#: refused spelling cost a correction round.
ESTIMATE = re.compile(
    r"^\**estimate\**:\**\s*(?P<amount>[0-9]+)\s*"
    r"(?P<unit>minutes|mins|min|m|hours|h)\**\.?\**$",
    re.IGNORECASE,
)
_MINUTES_PER_UNIT = {"minutes": 1, "mins": 1, "min": 1, "m": 1, "hours": 60, "h": 60}

#: A Linear issue key, as a precondition line and a blocking relation name one.
ISSUE_KEY = r"[A-Z][A-Z0-9]*-[0-9]+"

#: The line after a phase's estimate names a prerequisite: a merged branch,
#: a completed issue, or operator approval obtained by the worker. Fixed forms
#: keep human decisions separate from external-work lookups. The coordinator
#: checks external work before dispatch and passes the name to `git fetch` and the key
#: to `orca linear` (`coordination.next_assignment`): the name grammar keeps a
#: refspec, an option, and shell syntax out of those arguments.
PRECONDITION = re.compile(
    r"^Precondition: (?:branch (?P<branch>(?!.*\.\.)[A-Za-z0-9][A-Za-z0-9._/-]*) "
    rf"merged|issue (?P<issue>{ISSUE_KEY}) done|(?P<operator>operator approval))$"
)
_PRECONDITION_LABEL = re.compile(r"precondition:\s*", re.IGNORECASE)
_QUOTED_NAME = re.compile(
    r"(?P<kind>branch|issue) `(?P<name>[^`]+)` (?P<end>merged|done)"
)


def normalized_precondition(line: str) -> str:
    """The canonical form of a precondition line whose label
    `_PRECONDITION_LABEL` matches: the label in any letter case, one pair of
    backticks around the whole name or key, and a trailing period are the
    spellings a plan author writes by hand. Only these change, so
    `PRECONDITION` still checks the name itself before it reaches `git
    fetch` or `orca linear`."""
    text = line.strip()
    label = _PRECONDITION_LABEL.match(text)
    body = (text[label.end() :] if label else text).removesuffix(".")
    quoted = _QUOTED_NAME.fullmatch(body)
    if quoted:
        body = f"{quoted['kind']} {quoted['name']} {quoted['end']}"
    return f"Precondition: {body}"


@dataclass(frozen=True)
class Precondition:
    """The work a phase waits for: branch, issue, or operator approval."""

    kind: str
    name: str

    @property
    def work(self) -> str:
        """The blocking work in the plan line's own words."""
        if self.kind == "operator":
            return "operator approval"
        return (
            f"{self.kind} {self.name} {'merged' if self.kind == 'branch' else 'done'}"
        )


@dataclass(frozen=True)
class ParsedPhase:
    """One plan phase and its one-based readable-line span."""

    id: str
    line: int
    body_start: int
    body_end: int


def _readable_lines(text: str) -> list[str]:
    """Plan lines with fenced and HTML-commented lines blanked, indexes kept."""
    readable: list[str] = []
    commented = False
    for line in _outside_fences(text):
        hidden = commented or "<!--" in line
        offset = 0
        while True:
            marker = "-->" if commented else "<!--"
            position = line.find(marker, offset)
            if position < 0:
                break
            commented = not commented
            offset = position + len(marker)
        readable.append("" if hidden else line)
    return readable


def parse_phases(text: str) -> list[ParsedPhase]:
    """The plan's phases with source lines and isolated body spans."""
    lines = _readable_lines(text)
    boundaries = [
        index for index, line in enumerate(lines) if _PHASE_LIKE_HEADING.match(line)
    ]
    parsed: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        match = _PHASE_HEADING.fullmatch(line)
        if match is None:
            continue
        phase = match.group("phase")
        if lifecycle.PHASE_ID.fullmatch(phase):
            parsed.append((index, phase))

    phases: list[ParsedPhase] = []
    for index, phase in parsed:
        next_boundary = next(
            (boundary for boundary in boundaries if boundary > index), len(lines)
        )
        phases.append(
            ParsedPhase(
                id=phase,
                line=index + 1,
                body_start=index + 2,
                body_end=next_boundary,
            )
        )
    return phases


def read_phases(text: str) -> list[str]:
    """The plan's phase identifiers, in plan order."""
    return [phase.id for phase in parse_phases(text)]


def phase_estimates(text: str) -> dict[str, int | None]:
    """Each phase's estimate in minutes from the first non-blank line of its
    body, or None when that line is not one `ESTIMATE` line with a positive
    whole number."""
    lines = _readable_lines(text)
    estimates: dict[str, int | None] = {}
    for phase in parse_phases(text):
        body = lines[phase.body_start - 1 : phase.body_end]
        first = next((line.strip() for line in body if line.strip()), "")
        match = ESTIMATE.fullmatch(first)
        minutes = (
            int(match["amount"]) * _MINUTES_PER_UNIT[match["unit"].lower()]
            if match
            else 0
        )
        estimates[phase.id] = minutes if minutes > 0 else None
    return estimates


def _precondition_lines(text: str) -> dict[str, str]:
    """Each phase's line directly after its estimate, as written, when it
    starts with the `Precondition:` label in any letter case. A
    `Precondition:` sentence elsewhere in a phase is prose: closed plans hold
    such sentences in their security notes."""
    lines = _readable_lines(text)
    found: dict[str, str] = {}
    for phase in parse_phases(text):
        body = [
            line.strip()
            for line in lines[phase.body_start - 1 : phase.body_end]
            if line.strip()
        ]
        if (
            len(body) > 1
            and ESTIMATE.fullmatch(body[0])
            and _PRECONDITION_LABEL.match(body[1])
        ):
            found[phase.id] = body[1]
    return found


def phase_preconditions(text: str) -> dict[str, Precondition | None]:
    """Each phase's parsed precondition, or None when it states none or the
    line has no supported form; the inventory freeze refuses that case."""
    preconditions: dict[str, Precondition | None] = dict.fromkeys(read_phases(text))
    for phase, line in _precondition_lines(text).items():
        match = PRECONDITION.fullmatch(normalized_precondition(line))
        if match:
            kind = next(
                kind for kind in ("branch", "issue", "operator") if match.group(kind)
            )
            preconditions[phase] = Precondition(kind, match.group(kind))
    return preconditions


def operator_approval_question(phase: str) -> str:
    """The existing decision's exact subject for a phase's approval."""
    return f"Operator approval for {phase}"


PHASE_ACTIONS = ("proceed", "complete-changed", "block")


def approval_phase(question: str) -> str:
    """Read only the exact phase subject, with an optional question ID."""
    subject = re.sub(r"^\[Q[1-9][0-9]*\] ", "", question)
    prefix = "Operator approval for "
    phase = subject.removeprefix(prefix)
    return (
        phase
        if subject.startswith(prefix) and lifecycle.PHASE_ID.fullmatch(phase)
        else ""
    )


def phase_answer(record: dict[str, Any], phase: str) -> tuple[dict[str, Any], str]:
    """The latest applicable answer and its permitted action.

    Select before checking authority: a later invalid answer must not expose
    an earlier permission. A declined default alone permits no changed work.
    """
    answer = next(
        (
            d
            for d in reversed(record.get("decisions") or [])
            if approval_phase(str(d.get("question") or "")) == phase
        ),
        {},
    )
    if answer.get("decided_by") != "user" or str(
        answer.get("decision") or ""
    ).strip().lower() in ("", "explain"):
        return answer, ""
    if "phase_action" in answer:
        if lifecycle.phase_action_problems(answer):
            return answer, ""
        return answer, str(answer["phase_action"])
    if answer.get("default_accepted") is True:
        return answer, "proceed"
    # A legacy decline can direct changed completion or a stop. Its worker
    # records that interpretation; dispatch must not infer a blocking action.
    return answer, ""


def closure_question(finding: str, review: str) -> str:
    """The exact subject of the question that closes one missing-evidence
    finding of one review without a passed rerun."""
    return f"Close {finding} in {review} without a passed rerun"


def closure_decision(
    record: dict[str, Any],
    review: str,
    finding: Finding,
    row: FindingDecision | None = None,
    review_stage: str = "",
) -> str:
    """The latest answer's ID when it authorizes closure without a passed rerun.

    Select across both question subjects before checking permission, so a
    later refusal or invalid proof cannot expose an older authorization.
    A finding deferral needs the bound answer's proof and its report citation:
    report text and user attribution alone do not prove an operator answer.
    """
    answer = next(
        (
            decision
            for decision in reversed(record.get("decisions") or [])
            if _same_decision_scope(record, review, decision.get("review", ""), finding.id)
            and (
                (subject := str(decision.get("question") or "").split("] ", 1)[-1])
                == closure_question(finding.id, decision["review"])
                or _matches_finding_question(subject, finding.id, decision["review"])
            )
        ),
        {},
    )
    words = str(answer.get("decision") or "").strip().lower()
    if answer.get("decided_by") != "user" or words in ("", "explain"):
        return ""
    if str(answer.get("question") or "").split("] ", 1)[-1] == closure_question(finding.id, answer["review"]):
        return (
            str(answer.get("id") or "")
            if answer.get("default_accepted") is True
            else ""
        )
    klass = (
        bound_question_class(record, review_stage, finding) or finding.decision_class
    )
    if (
        row is not None
        and row.decided_by == "user"
        and words.startswith("defer")
        and _has_bound_answer(
            {**record, "decisions": [answer]}, review, finding.id, row.cells, klass
        )
    ):
        return str(answer["id"])
    return ""


def phase_heading_problems(path: str, text: str) -> list[str]:
    """Malformed, duplicate, missing, or misplaced plan phase headings."""
    readable = _readable_lines(text)
    problems: list[str] = []
    for line_number, line in enumerate(readable, start=1):
        if not _PHASE_LIKE_HEADING.match(line):
            continue
        match = _PHASE_HEADING.fullmatch(line)
        if match is None or lifecycle.PHASE_ID.fullmatch(match.group("phase")) is None:
            problems.append(
                f"{path}:{line_number}: malformed phase heading {line!r}; expected "
                "'## ph<number>-<meaningful-name> — <title>' or the "
                "'ph<number>r-' remediation form, with no leading zero and at "
                "most 64 characters"
            )

    phases = parse_phases(text)
    seen: dict[str, int] = {}
    expected_number = 1
    remediation_numbers: set[int] = set()
    for index, phase in enumerate(phases):
        match = lifecycle.PHASE_ID.fullmatch(phase.id)
        assert match is not None
        number = int(match.group("number"))
        remediation = bool(match.group("remediation"))
        if phase.id in seen:
            problems.append(
                f"{path}:{phase.line}: phase {phase.id!r} appears twice; first at "
                f"line {seen[phase.id]}"
            )
        else:
            seen[phase.id] = phase.line

        if remediation:
            if number in remediation_numbers:
                problems.append(
                    f"{path}:{phase.line}: phase {phase.id!r} is a second "
                    f"remediation phase for ph{number}"
                )
            remediation_numbers.add(number)
            previous = phases[index - 1] if index else None
            previous_match = (
                lifecycle.PHASE_ID.fullmatch(previous.id)
                if previous is not None
                else None
            )
            if (
                previous_match is None
                or int(previous_match.group("number")) != number
                or bool(previous_match.group("remediation"))
            ):
                problems.append(
                    f"{path}:{phase.line}: remediation phase {phase.id!r} must be "
                    f"directly after its parent ph{number}"
                )
            continue

        if number != expected_number:
            problems.append(
                f"{path}:{phase.line}: phase {phase.id!r} has number {number}; "
                "base phase numbers are contiguous in plan order and start at 1"
            )
        expected_number += 1
    return problems


def plan_problems(root: Path, path: str, *, freeze: bool = False) -> list[str]:
    """The plan's phase identifiers are complete, ordered, and fully written.

    `freeze` adds the estimate line every phase states and the form of the
    precondition line after it: only the inventory freeze asks for them, so a
    plan frozen before either existed still validates.
    """
    file = root / path
    try:
        if not file.is_file():
            return [f"the plan {path} does not exist"]
        text = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return [f"the plan {path} could not be read: {error}"]
    phases = parse_phases(text)
    problems = []
    if not phases:
        problems.append(f"{path}: a completed plan states at least one phase")
    problems += phase_heading_problems(path, text)
    if phases:
        problems += _phase_section_problems(path, text, phases)
    if freeze:
        problems += [
            f"{path}: phase {phase} does not open its body with one "
            "`Estimate: <n> <unit>` line, n a positive whole number and the "
            "unit min, mins, minutes, m, h, or hours"
            for phase, minutes in phase_estimates(text).items()
            if minutes is None
        ]
        problems += [
            f"{path}: phase {phase} states {line!r} after its estimate; a "
            "precondition is `Precondition: branch <name> merged` or "
            "`Precondition: issue <KEY> done` or `Precondition: operator approval`"
            for phase, line in _precondition_lines(text).items()
            if PRECONDITION.fullmatch(normalized_precondition(line)) is None
        ]
    return problems


def _phase_section_problems(
    path: str, text: str, phases: list[ParsedPhase]
) -> list[str]:
    lines = _readable_lines(text)
    problems: list[str] = []
    for phase in phases:
        block = "\n".join(lines[phase.body_start - 1 : phase.body_end])
        missing = [section for section in PHASE_SECTIONS if section not in block]
        if missing:
            problems.append(f"{path}: phase {phase.id!r} is missing {missing}")
    return problems


# --- the phase file lists --------------------------------------------------------

#: The list item that names the files a phase creates, each path from the
#: repository root in backticks (`templates/plan.md`, "Files").
_NEW_FILES = re.compile(r"^\s*[-*] New:")
_CODE_SPAN = re.compile(r"`([^`\n]+)`")
#: A code span that names something in code: an identifier, dotted or called.
_SYMBOL = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*(?:\(\))?")
#: A type name: a CapWords identifier, the way the code names a class.
_TYPE_NAME = re.compile(r"[A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-9]*)*")
#: Where a type that already exists is named: not the documents, which name
#: planned types too.
_CODE_PATHSPEC = (".", ":(exclude)docs")


@dataclass(frozen=True)
class PlanFileCheck:
    """What `plan_file_check` found: lines that refuse the plan, and lines
    that only report."""

    refused: tuple[str, ...]
    reported: tuple[str, ...]


def plan_file_check(
    root: Path, path: str, implemented_phases: tuple[str, ...]
) -> PlanFileCheck:
    """Each phase's Files against the repository and against its own Scope.

    Refused: a `New:` path that `git ls-files` lists in a phase without
    implemented coverage. A pending phase that calls an existing file new
    writes the whole file and drops what it held; a plan did that to a test
    module with ten tests, and verification passed, because a removed test
    cannot fail. Implemented phases keep their original `New:` labels.

    Reported: a type name the Files names and the Scope does not, and a type
    the Scope names that no code names yet and the Files does not: one type
    with two names, or a planned type with no file.
    """
    try:
        text = (root / path).read_text(encoding="utf-8") if path else ""
    except (OSError, UnicodeDecodeError):
        return PlanFileCheck((), ())  # `plan_problems` reports the read failure.
    lines = _readable_lines(text)
    phases = []
    for phase in parse_phases(text):
        files = _phase_section(lines, phase, "### Files")
        scope = "\n".join(_phase_section(lines, phase, "### Scope"))
        listed = "\n".join(files)
        phases.append(
            (
                phase.id,
                _new_files(files),
                [n for n in _type_names(root, listed) if not _names(scope, n)],
                [n for n in _type_names(root, scope) if not _names(listed, n)],
            )
        )
    tracked = _tracked(root, [file for _, new, _, _ in phases for file in new])
    existing = _named_in_code(
        root, {n for _, _, _, unlisted in phases for n in unlisted}
    )
    refused: list[str] = []
    reported: list[str] = []
    for phase_id, new, unscoped, unlisted in phases:
        refused += [
            f"{path}: {phase_id} marks `{file}` new, and `git ls-files` lists it"
            for file in new
            if phase_id not in implemented_phases and file in tracked
        ]
        reported += [
            f"{path}: {phase_id}: the Files names the type `{name}`, which the "
            "Scope does not name"
            for name in unscoped
        ]
        reported += [
            f"{path}: {phase_id}: the Scope names the new type `{name}`, which the "
            "Files does not name"
            for name in unlisted
            if name not in existing
        ]
    return PlanFileCheck(tuple(refused), tuple(reported))


def _phase_section(lines: list[str], phase: ParsedPhase, heading: str) -> list[str]:
    """The readable lines of one phase section, up to the next `###` heading."""
    inside = False
    found: list[str] = []
    for line in lines[phase.body_start - 1 : phase.body_end]:
        if line.startswith("### "):
            inside = line.startswith(heading)
        elif inside:
            found.append(line)
    return found


def _new_files(lines: list[str]) -> list[str]:
    """The repository paths of the `New:` items, with their deeper lines."""
    paths: list[str] = []
    indent: int | None = None
    for line in lines:
        depth = len(line) - len(line.lstrip())
        if _NEW_FILES.match(line):
            indent = depth
        elif indent is not None and (not line.strip() or depth <= indent):
            indent = None
        if indent is not None:
            paths += [
                posixpath.normpath(span.strip())
                for span in _CODE_SPAN.findall(line)
                if not span.strip().startswith("/")
            ]
    return list(dict.fromkeys(paths))


def phase_file_paths(root: Path, path: str, phases: tuple[str, ...]) -> list[str]:
    """The code spans in the Files of the named phases, in plan order.

    A span that is not a path is harmless to a caller that tests each one against
    a path rule, so no span is filtered here.
    """
    try:
        text = (root / path).read_text(encoding="utf-8") if path else ""
    except (OSError, UnicodeDecodeError):
        return []
    lines = _readable_lines(text)
    spans: list[str] = []
    for phase in parse_phases(text):
        if phase.id in phases:
            for line in _phase_section(lines, phase, "### Files"):
                spans += [span.strip() for span in _CODE_SPAN.findall(line)]
    return list(dict.fromkeys(spans))


def _type_names(root: Path, text: str) -> list[str]:
    """The type names in the code spans of `text`, in order; a span that
    names a file, such as `Makefile`, is a path."""
    names: list[str] = []
    for span in (span.strip() for span in _CODE_SPAN.findall(text)):
        if not _SYMBOL.fullmatch(span) or (root / span).exists():
            continue
        names += [
            part
            for part in span.removesuffix("()").split(".")
            if _TYPE_NAME.fullmatch(part)
        ]
    return list(dict.fromkeys(names))


def _names(text: str, name: str) -> bool:
    return re.search(rf"\b{re.escape(name)}\b", text) is not None


def _tracked(root: Path, paths: list[str]) -> set[str]:
    """The paths `git ls-files` lists: a tracked file, or a directory that
    holds one."""
    if not paths:
        return set()
    listed = subprocess.run(
        ["git", "--literal-pathspecs", "ls-files", "-z", "--", *paths],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split("\0")
    return {
        path
        for path in paths
        if any(file == path or file.startswith(f"{path}/") for file in listed)
    }


def _named_in_code(root: Path, names: set[str]) -> set[str]:
    """The names that Python or a tracked file outside the documents already
    holds."""
    known = names.intersection(vars(builtins))
    searched = sorted(names - known)
    if not searched:
        return known
    patterns = [argument for name in searched for argument in ("-e", name)]
    found = subprocess.run(
        ["git", "grep", "-I", "-h", "-o", "-w", "-F", *patterns, "--", *_CODE_PATHSPEC],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    return known | names.intersection(found)


# --- phase identity across the record --------------------------------------------


def phase_map_problems(root: Path, state: dict[str, Any]) -> list[str]:
    """Every stored phase identifier still names a phase the plan states.

    A phase identifier is a permanent cross-record link: the history entry that
    covered it, the execution row that timed it, the `phases_added` of a resolve
    pass, and a repeated review's filename all address the same phase by it. A
    renamed suffix keeps the number and breaks all four at once, which is why
    the check runs before a write and not after.
    """
    plan = str((state.get("documents") or {}).get("plan") or "")
    if not plan or not (root / plan).is_file():
        return []
    try:
        declared = set(read_phases((root / plan).read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError):
        return []  # `plan_problems` reports the read failure once.
    if not declared:
        return []
    problems: list[str] = []
    # A closed cycle's rows name the plan that closed with it.
    floor = lifecycle.phase_link_floor(state)
    for where, phase in _stored_phases(state, floor=floor):
        if phase not in declared:
            problems.append(
                f"{where} names phase {phase!r}, which {plan} does not state; "
                f"the plan states {sorted(declared)}"
            )
    return problems


def inventory_plan_problems(root: Path, state: dict[str, Any]) -> list[str]:
    """The reviewed plan still states the frozen obligations in their order."""
    if not lifecycle.has_inventory(state):
        return []
    if lifecycle.settled_inventory(state):
        # A reopened record's inventory was discharged by its close, so it no
        # longer binds the plan: the new cycle rewrites the plan document, and
        # the next freeze-stage begin replaces the inventory from it.
        return []
    plan = str((state.get("documents") or {}).get("plan") or "")
    if not plan or not (root / plan).is_file():
        return []  # `plan_problems` owns a missing or unreadable plan.
    try:
        declared = read_phases((root / plan).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return []  # `plan_problems` reports the read failure once.
    frozen = [
        str(item.get("id"))
        for item in state.get("phases") or []
        if isinstance(item, dict)
    ]
    if declared == frozen:
        return []
    return [
        f"{plan}: plan phases {declared} do not equal the frozen inventory "
        f"{frozen}; a frozen phase is never added, deleted, renamed, or reordered "
        "through the plan, and a resolve pass appends one through phases_added"
    ]


def _stored_phases(
    state: dict[str, Any], *, floor: int | None = None
) -> list[tuple[str, str]]:
    """Every place the record stores a phase identifier, with where it is.

    `floor` is `lifecycle.phase_link_floor`: entries and rows at or below it
    belong to a cycle an earlier close audited and are left out.
    """
    stored: list[tuple[str, str]] = []
    for index, entry in enumerate(state.get("history") or []):
        if not isinstance(entry, dict):
            continue
        if floor is not None and not _past_floor(entry.get("seq"), floor):
            continue
        where = f"history[{index}] ({entry.get('stage')})"
        stored += [(where, str(p)) for p in entry.get("phases") or []]
        for pindex, result in enumerate(entry.get("resolution") or []):
            stored += [
                (f"{where}.resolution[{pindex}] phases_added", str(p))
                for p in result.get("phases_added") or []
            ]
    for index, row in enumerate(state.get("execution") or []):
        if not (isinstance(row, dict) and row.get("kind") == "phase"):
            continue
        if floor is not None and not _past_floor(row.get("seq"), floor):
            continue
        stored.append((f"execution[{index}]", str(row.get("phase"))))
    return stored


def _past_floor(seq: Any, floor: int) -> bool:
    return isinstance(seq, int) and seq > floor


def repeated_review_problems(root: Path, state: dict[str, Any]) -> list[str]:
    """A repeated review's filename suffix names the first phase it covers.

    One workspace holds every review of a feature, so the filename is the only
    thing that tells two `code-review` documents apart. A suffix that names
    something else — a word, a phase the review did not cover — sends a reader
    to the wrong file. A bare counter (`plan-review-2.md`) is the one other
    legal suffix: a repeat of a review that covers no phases has nothing else
    to be named after.
    """
    plan = str((state.get("documents") or {}).get("plan") or "")
    try:
        declared = (
            read_phases((root / plan).read_text(encoding="utf-8"))
            if plan and (root / plan).is_file()
            else []
        )
    except (OSError, UnicodeDecodeError):
        return []  # `plan_problems` reports the read failure once.
    if not declared:
        return []
    problems: list[str] = []
    # A suffix is a stored phase identifier (`phase_map_problems`), so an
    # earlier cycle's review names that cycle's plan and is left out.
    floor = lifecycle.phase_link_floor(state)
    for index, entry in enumerate(state.get("history") or []):
        if (
            not isinstance(entry, dict)
            or entry.get("stage") not in workflow_rules.REVIEW_STAGES
        ):
            continue
        if floor is not None and not _past_floor(entry.get("seq"), floor):
            continue
        stage = str(entry.get("stage"))
        path = str(entry.get("review") or "")
        name = path.rsplit("/", 1)[-1].removesuffix(".md")
        if not name.startswith(f"{stage}-"):
            continue
        suffix = name[len(stage) + 1 :]
        if suffix.isdigit():
            continue
        covered = [str(p) for p in entry.get("phases") or []]
        expected = _first_declared(covered, declared)
        if expected is None:
            problems.append(
                f"history[{index}] repeats {stage} as {path!r} but covers no phase "
                "the plan states"
            )
        elif suffix != expected:
            problems.append(
                f"history[{index}] repeats {stage} as {path!r}; the suffix names "
                f"the first phase it covers, {expected!r}"
            )
    return problems


def _first_declared(covered: list[str], declared: list[str]) -> str | None:
    for phase in declared:
        if phase in covered:
            return phase
    return None


# --- operator notes --------------------------------------------------------------


def operator_note_problems(root: Path, path: str) -> list[str]:
    from adlc import config

    file = root / path
    if not file.is_file():
        return [f"the operator note {path} does not exist"]
    required_lines = config.load_config(root).operator_note_required_lines
    if not required_lines:
        return []
    text = file.read_text(encoding="utf-8")
    return [
        f"{path} states no '{line}' line"
        for line in required_lines
        if line not in text
    ]
