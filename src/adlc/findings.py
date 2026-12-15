"""One row for each decided review finding, across every feature record.

A review report records each finding with its confirmed decision, and the KPI
block counts them for one feature. Nothing read them across features, so a
defect that authors repeat and an objection that critics repeat stayed visible
only by chance. `./adlc findings` prints the rows; the audit procedure
(`references/review-findings-audit.md`) groups them. The extractor makes no
model call and no network call, and writes nothing, so two runs on one commit
give the same bytes.

A commit is read with `git ls-tree` and `git cat-file`, and not with
`git archive` or a checkout: an `export-ignore` attribute cannot hide a report,
and no filter of the repository runs.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from adlc import documents, execution, kpi, review_import, stops, workspace
from adlc.state import StateError

#: The columns of one row, in output order.
COLUMNS: tuple[str, ...] = (
    "feature",
    "stage",
    "provider",
    "model",
    "finding_id",
    "kind",
    "severity_or_action",
    "scope_revision",
    "decision_outcome",
    "title",
    "paths",
)

#: The zone of an operator's calendar day, as every displayed date uses it.
_DISPLAY_ZONE = ZoneInfo("America/Toronto")

_MARKS = re.compile(r"[*_`]")
#: A cell can start with who decided, or with the decision id that decided it:
#: `default: fix now`, `D26: reject …`, `D15 (Q3): fix differently`,
#: `Per D14, accept …`, `operator closure (D14): closed without …`.
_DECIDER_PREFIX = re.compile(
    r"^(?:default|user|d\d+(?:\s*\(q\d+\))?|per d\d+|operator closure\s*\(d\d+\))"
    r"\s*(?::|—|-|,)\s*"
)
#: A security decision starts with its classified action: `act: fix now`.
_ACTION_PREFIX = re.compile(
    rf"^({'|'.join(sorted(documents.ACTIONS, key=len, reverse=True))})\b\s*(?::|—|\.|$)\s*"
)
#: The leading forms that state a finding left without a fix, read from the
#: decision cells of real records.
_NOT_FIXED: tuple[str, ...] = (
    "not fixed",
    "out of scope",
    "accept",
    "risk accepted",
    "close without",
    "closed without",
)
#: A cell that starts with none of the decision forms can still state, in its
#: text, that the finding closed without its repair: an accepted omission, a
#: closure that claims no passing result, or work that went to a later owner.
#: These are the statements of real records; a cell that reports a completed
#: repair in other words (`rerun …`, `closed after the review`) has none.
_NO_REPAIR = re.compile(
    r"\bnot fixed\b|\bdoes not fix\b|\bnot the proposed fix\b"
    r"|\bclaims no passing\b|\baccepted the feature without\b"
    r"|\baccept(?:ed)? (?:the |these )?(?:missing|omissions?)\b"
    r"|\bmoved to follow-up\b"
)
_CODE_SPAN = re.compile(r"`([^`\n]+)`")
#: `plan.md:74, 76, 85-90` cites lines of one path: critics write the list
#: with and without a space after each comma.
_LINE_SUFFIX = re.compile(r":\d[\d,\-– ]*$")
#: `~/.claude/settings.json` is cited as written: the reader expands no home
#: directory and opens no cited file.
_PATH_CHARACTERS = re.compile(r"^(?:~/)?[\w.@()/ -]+$")
_OPTION = re.compile(r"^--?[A-Za-z]")
#: A token without a directory separator is a path only with one of these
#: endings, because `entry.get` and `row.decision` have the same form.
_FILE_ENDING = re.compile(
    r"\.(?:py|md|yml|yaml|json|toml|txt|sh|ts|tsx|js|jsx|sql|html|css|cfg|ini|lock)$"
)
#: `.gitignore` has the form of the attribute `.parent` and of the CSS class
#: `.field`, so a name of this form is a path only when it is one of these.
#: `.critic-<stage>.log` is the log that ADLC writes for a critic.
_DOTFILE = re.compile(
    r"^\.(?:env(?:\.[\w.-]+)?|[a-z]+ignore|gitattributes|editorconfig"
    r"|python-version|worktreeinclude|critic-[\w-]+\.log)$"
)


@dataclass
class Summary:
    """What one extraction read, for the line the command prints after the rows."""

    findings: int = 0
    active: set[str] = field(default_factory=set)
    archived: set[str] = field(default_factory=set)
    undecided: int = 0
    frozen: int = 0
    missing_reports: int = 0
    unreadable: list[str] = field(default_factory=list)

    def line(self) -> str:
        return (
            f"{self.findings} findings from {len(self.active) + len(self.archived)} "
            f"features ({len(self.active)} active, {len(self.archived)} archived); "
            f"{self.undecided} without a confirmed decision; "
            f"{self.frozen} frozen records skipped; "
            f"{self.missing_reports} reports not found"
        )


def decision_outcome(decision: str) -> str:
    """`fixed`, `deferred`, `rejected`, or `do_not_add`, from a decision cell.

    The cell is free text that starts with the decision. `defer` and `reject`
    are read by the predicate of the rejected-finding rate. The other forms
    are the ones real cells use for a finding left without a fix: an accepted
    risk, a scope cut, a closure without the repair, and a security finding
    whose classified action only records or tracks it. A cell that starts
    with none of these forms and with no fix is searched for the statement.
    """
    text = _DECIDER_PREFIX.sub("", _MARKS.sub("", decision).strip().lower())
    action = _ACTION_PREFIX.match(text)
    if action:
        text = text[action.end() :]
    if text.startswith("do not add"):
        return "do_not_add"
    if text.startswith("not fixed as proposed"):
        # The proposed change was refused and the cell names no other repair.
        return "rejected"
    if stops.is_deferred_or_rejected(text):
        return "deferred" if text.startswith("defer") else "rejected"
    if text.startswith(_NOT_FIXED):
        return "deferred"
    if action and action.group(1).startswith("track") and not text.startswith("fix"):
        return "deferred"
    if not text.startswith("fix") and _NO_REPAIR.search(text):
        return "deferred"
    return "fixed"


def cited_paths(body: str) -> list[str]:
    """The path-form code spans of a finding's text, each once, in order."""
    paths: list[str] = []
    for token in _CODE_SPAN.findall(body):
        candidate = _LINE_SUFFIX.sub("", token.strip())
        if not _PATH_CHARACTERS.match(candidate):
            continue
        if " " in candidate:
            # `docs/ADLC - guide.md` is a path. A command that names a file is
            # not: its first word is a program, or one of its words is an option.
            words = candidate.split()
            is_path = (
                "/" in words[0]
                and not any(_OPTION.match(word) for word in words)
                and bool(_FILE_ENDING.search(candidate))
            )
        else:
            is_path = (
                "/" in candidate
                or bool(_FILE_ENDING.search(candidate))
                or bool(_DOTFILE.match(candidate))
            )
        if is_path and candidate not in paths:
            paths.append(candidate)
    return paths


def _plain(value: Any) -> str:
    """One cell: a tab or a line break would split the row."""
    return re.sub(r"[\t\r\n]+", " ", str(value or "")).strip()


def _decision_instant(entry: dict[str, Any]) -> datetime | None:
    """When the entry's decisions were complete: its last resolve pass."""
    finished = [
        item.get("finished")
        for item in entry.get("resolution") or []
        if isinstance(item, dict) and item.get("finished")
    ]
    try:
        return datetime.fromisoformat(
            str(finished[-1] if finished else entry.get("finished")).replace(
                "Z", "+00:00"
            )
        )
    except ValueError:
        return None


def _title(finding: documents.Finding) -> str:
    """The finding's title without the severity word its heading leads with."""
    if not finding.severity:
        return finding.title
    return re.split(r"—|--", finding.title, maxsplit=1)[1].strip()


def extract(
    root: Path, since: datetime | None = None
) -> tuple[list[dict[str, str]], Summary]:
    """Every decided finding of the live records under `root`, in a fixed order."""
    summary = Summary()
    keyed: list[tuple[tuple[str, str, int, int], dict[str, str]]] = []
    for path in workspace.state_paths(root):
        source = path.relative_to(root).as_posix()
        try:
            record = workspace.read_yaml(path)
        except (OSError, UnicodeError, yaml.YAMLError) as error:
            summary.unreadable.append(f"{source}: {type(error).__name__}")
            continue
        if not execution.is_live(record):
            summary.frozen += 1
            continue
        slug = str(record.get("slug") or path.parent.name)
        archived = workspace.is_archived(root, path.parent)
        texts = kpi.review_texts(root, record, path.parent)
        for entry in record.get("history") or []:
            if not isinstance(entry, dict) or not entry.get("findings"):
                continue
            text = texts.get(str(entry.get("review") or ""))
            if text is None:
                summary.missing_reports += 1
                continue
            stated = {item.id: item for item in documents.entry_findings(entry, text)}
            confirmed = _confirmed(text)
            bodies = _bodies(entry, text)
            instant = _decision_instant(entry)
            for position, identifier in enumerate(map(str, entry["findings"])):
                decided = confirmed.get(identifier)
                # A row without a decision or without a recognized decider is
                # a draft: the resolve pass refuses it, and the rejected-finding
                # rate does not count it.
                if (
                    decided is None
                    or not decided.decision
                    or decided.decided_by not in documents.DECIDERS
                ):
                    summary.undecided += 1
                    continue
                if since is not None and (instant is None or instant < since):
                    continue
                finding = stated.get(identifier)
                if finding is None:
                    level, revision, title = "unknown", "unknown", ""
                else:
                    level = finding.action if finding.is_security else finding.severity
                    revision, title = finding.revision, _title(finding)
                row = {
                    "feature": slug,
                    "stage": entry.get("stage"),
                    "provider": entry.get("provider"),
                    "model": entry.get("model"),
                    "finding_id": identifier,
                    "kind": identifier[:1],
                    "severity_or_action": level or "unknown",
                    "scope_revision": revision,
                    "decision_outcome": decision_outcome(decided.decision),
                    "title": title,
                    "paths": ";".join(cited_paths(bodies.get(identifier, ""))),
                }
                keyed.append(
                    (
                        (
                            str(record.get("created") or ""),
                            slug,
                            int(entry.get("seq") or 0),
                            position,
                        ),
                        {name: _plain(row[name]) for name in COLUMNS},
                    )
                )
                (summary.archived if archived else summary.active).add(slug)
    rows = [row for _, row in sorted(keyed, key=lambda item: item[0])]
    summary.findings = len(rows)
    return rows, summary


def _confirmed(text: str) -> dict[str, documents.FindingDecision]:
    """The rows of the report's confirmed-decisions section, by finding id.

    The heading is read outside code fences, so an example of the table that a
    report quotes before its own section is not the section. The section ends
    at the next heading of its level or above: a row of a later section, such
    as a list of proposed decisions, is not a confirmed one.
    """
    lines = documents._outside_fences(text)
    for index, line in enumerate(lines):
        if line.strip() != documents.CONFIRMED_HEADING:
            continue
        section: list[str] = []
        for following in lines[index + 1 :]:
            if following.startswith(("# ", "## ")):
                break
            section.append(following)
        return documents.finding_decision_rows("\n".join(section))
    return {}


def _bodies(entry: dict[str, Any], text: str) -> dict[str, str]:
    """The whole text of each finding, by the id that the record gives it.

    An imported report keeps the critic's own headings, and the record numbers
    the findings again: `F1` of a second report can be `F3` of the record, and
    the report can hold another `F3`. The record keeps the id that the critic
    wrote and the start of the finding's text, and the two name the heading. A
    report that changed after the import has no such heading, and the excerpt
    itself is then read.
    """
    records = entry.get("finding_records")
    if not records:
        return documents.finding_bodies(text, entry.get("findings"))

    # Prefer in-section matches, then pair the selected blocks in report order.
    ids: dict[tuple[str, str], list[str]] = defaultdict(list)
    bodies = {}
    for row in records:
        if isinstance(row, dict):
            identifier = str(row.get("id") or "")
            excerpt = str(row.get("excerpt") or "")
            ids[str(row.get("source_id") or ""), excerpt].append(identifier)
            bodies[identifier] = excerpt

    matches: dict[tuple[str, str], list[tuple[bool, int, str]]] = defaultdict(list)
    for index, (inside, item, body) in enumerate(review_import.finding_texts(text)):
        key = (item["source_id"], item["excerpt"])
        if key in ids:
            matches[key].append((not inside, index, body))
    for key, candidates in matches.items():
        selected = sorted(candidates)[:len(ids[key])]
        selected.sort(key=lambda block: block[1])
        for identifier, (_, _, body) in zip(ids[key], selected, strict=False):
            bodies[identifier] = body
    return bodies


def _git(root: Path, *arguments: str, data: bytes | None = None) -> bytes:
    """The output of one read-only git command, or `StateError`.

    `GIT_NO_LAZY_FETCH` keeps a partial clone from fetching an object that it
    does not hold: the command makes no network call, and a missing object is
    reported and not read as an absent file.
    """
    result = subprocess.run(
        ["git", "-C", str(root), *arguments],
        input=data,
        capture_output=True,
        check=False,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    )
    if result.returncode:
        raise StateError(
            f"`git {' '.join(arguments[:2])}` failed: "
            f"{result.stderr.decode(errors='replace').strip() or 'no message'}",
            "check the commit with `git show --stat` and run the command again",
        )
    return result.stdout


def _write_blobs(root: Path, commit: str, paths: list[str], tree: Path) -> None:
    """Write the regular files of `commit` under `paths` into `tree`.

    Only `.yml` and `.md` files are read: a record and its review reports have
    these endings, and a workspace also holds evidence of any size.
    """
    listing = _git(root, "ls-tree", "-r", "-z", commit, "--", *paths)
    wanted: list[tuple[str, str]] = []
    for item in listing.decode().split("\0"):
        if not item:
            continue
        meta, name = item.split("\t", 1)
        mode, kind, blob = meta.split()
        if kind == "blob" and mode != "120000" and name.endswith((".yml", ".md")):
            wanted.append((blob, name))
    output = _git(
        root, "cat-file", "--batch", data="".join(f"{blob}\n" for blob, _ in wanted).encode()
    )
    position = 0
    for _, name in wanted:
        end = output.index(b"\n", position)
        header = output[position:end].split()
        if len(header) != 3 or header[1] != b"blob":
            raise StateError(
                f"this clone does not hold `{name}` of `{commit}`",
                "fetch the objects of that commit and run the command again",
            )
        size = int(header[2])
        target = tree / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(output[end + 1 : end + 1 + size])
        position = end + 1 + size + 1


@contextmanager
def _records_at(root: Path, commit: str) -> Iterator[Path]:
    """A temporary root that holds the feature records of `commit`.

    The configuration of that commit is read first, because it names the
    directory that held the records then; the current configuration can name
    another one after a move.
    """
    try:
        resolved = _git(
            root, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"
        )
    except StateError:
        raise StateError(
            f"`{commit}` names no commit of this repository",
            "pass a commit hash, a tag, or a branch",
        ) from None
    revision = resolved.decode().strip()
    with tempfile.TemporaryDirectory() as directory:
        tree = Path(directory)
        _write_blobs(root, revision, [".adlc/config.yml"], tree)
        try:
            features = workspace.features_dir(tree).as_posix()
        except StateError as error:
            raise StateError(
                f"the configuration of `{commit}` cannot be read: "
                f"{str(error).replace(directory, '').lstrip('/')}",
                "name a commit whose `.adlc/config.yml` is valid, or use `--since`",
            ) from None
        # The archive is inside the features directory, so one path reads both.
        _write_blobs(root, revision, [features], tree)
        yield tree


def main(
    root: Path, since: str = "", after_commit: str = "", at_commit: str = ""
) -> int:
    """Print the rows to standard output and the summary to standard error."""
    start: datetime | None = None
    if since:
        try:
            start = datetime.strptime(since, "%Y-%m-%d").replace(tzinfo=_DISPLAY_ZONE)
        except ValueError:
            raise StateError(
                f"`--since {since}` is not a calendar day",
                "pass the day as YYYY-MM-DD",
            ) from None
    if at_commit:
        with _records_at(root, at_commit) as tree:
            rows, summary = extract(tree, start)
    else:
        rows, summary = extract(root, start)
    if after_commit:
        # The records of that commit are read by the same function, and not
        # compared by time: a branch that decided a finding before the commit
        # and merged after it holds a row that the commit's tree does not.
        with _records_at(root, after_commit) as tree:
            earlier = {
                (row["feature"], row["finding_id"]) for row in extract(tree)[0]
            }
        rows = [
            row for row in rows if (row["feature"], row["finding_id"]) not in earlier
        ]
        summary.active = {row["feature"] for row in rows} & summary.active
        summary.archived = {row["feature"] for row in rows} & summary.archived
        summary.findings = len(rows)
    print("\t".join(COLUMNS))
    for row in rows:
        print("\t".join(row[name] for name in COLUMNS))
    for problem in summary.unreadable:
        print(f"adlc: unreadable record skipped: {problem}", file=sys.stderr)
    print(summary.line(), file=sys.stderr)
    return 0
