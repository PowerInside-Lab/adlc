"""The prediction never narrows the tests on an unusable answer, makes no
paid call that the operator did not configure, and keeps every key out of
its details and fixtures. No call here leaves the process.

Every no-usable-answer case is its own test, because each is a path on which
the map, not the model, selects the tests.
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.error
from collections.abc import Mapping
from email.message import Message
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from adlc import prediction
from adlc.prediction import Candidate, Request

FIXTURES = Path(__file__).parent / "fixtures" / "prediction"

#: A key shaped like a real one; no fixture, detail, or record may carry it.
KEY = "sk-ant-api03-TESTKEYVALUE0123456789"

REQUEST = Request(
    diff=(
        "diff --git a/backend/services/trackers.py b/backend/services/trackers.py\n"
        "-    return limit\n"
        "+    return limit + 1\n"
    ),
    candidates=(
        Candidate(
            module="backend/tests/test_trackers.py",
            tests=("test_the_limit_is_kept", "test_a_tracker_is_archived"),
            executed=("backend/services/trackers.py",),
        ),
        Candidate(module="backend/tests/test_projects.py", tests=("test_x",)),
    ),
)


class Recorder:
    """A transport that records the one call and answers from a fixture."""

    def __init__(self, answer: bytes | BaseException) -> None:
        self.answer = answer
        self.calls: list[tuple[str, dict[str, str], dict[str, Any], float]] = []

    def __call__(
        self, url: str, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> bytes:
        self.calls.append((url, dict(headers), json.loads(body), timeout))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def _fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _isolated(**values: str) -> dict[str, str]:
    """A minimal environment containing only the values the test supplies."""
    return dict(values)


def _environ(backend: str = "jev") -> dict[str, str]:
    return _isolated(
        **{prediction.BACKEND_VARIABLE: backend, prediction.JEV_KEY_VARIABLE: KEY}
    )


# --- Keys ---------------------------------------------------------------------------


def test_the_fixtures_carry_no_key() -> None:
    for fixture in FIXTURES.iterdir():
        text = fixture.read_text(encoding="utf-8")
        assert KEY not in text and "sk-ant-" not in text, fixture.name


# --- Configuration ---------------------------------------------------------------


@pytest.mark.parametrize(
    "environ",
    [
        {prediction.JEV_KEY_VARIABLE: KEY},
        {
            prediction.BACKEND_VARIABLE: "sonnet",
            prediction.JEV_KEY_VARIABLE: KEY,
        },
        {
            prediction.BACKEND_VARIABLE: "haiku",
            prediction.JEV_KEY_VARIABLE: KEY,
        },
    ],
    ids=[
        "a Jev key alone chooses no backend",
        "retired sonnet backend",
        "an unknown backend",
    ],
)
def test_the_environment_chooses_the_backend(environ: dict[str, str]) -> None:
    """A key without a valid chosen backend makes no paid call; control proves
    a valid `jev` environment invokes the transport."""
    answer = _jev_answers(m0=_choice("run"), m1=_choice("skip"))
    transport = Recorder(answer)

    result = prediction.predict(
        REQUEST, environ=_isolated(**environ), transport=transport
    )

    assert result.case == prediction.UNCONFIGURED
    assert not transport.calls, "an unconfigured backend calls nothing"

    control = Recorder(answer)
    ok = prediction.predict(REQUEST, environ=_environ("jev"), transport=control)
    assert ok.usable
    assert len(control.calls) == 1


# --- The cases that select nothing ------------------------------------------------


def _jev_answers(**answers: object) -> bytes:
    return json.dumps({"model": "jev-1.13.0", "answers": answers}).encode()


def _choice(choice: str) -> dict[str, object]:
    """A clear Choice answer for `choice`."""
    run = {"run": 0.95, "skip": 0.05}.get(choice, 0.0)
    probabilities = {"run": run, "skip": round(1 - run, 2)}
    if choice not in ("run", "skip"):
        probabilities = {choice: 1.0}
    return {
        "type": "choice",
        "choice": choice,
        "probabilities": probabilities,
        "confidence": 0.9,
    }


@pytest.mark.parametrize(
    ("backend", "answer", "case"),
    [
        ("jev", _jev_answers(m0=_choice("run")), prediction.MISSING),
        ("jev", b"not json", prediction.MALFORMED),
        (
            "jev",
            _jev_answers(m0=_choice("maybe"), m1=_choice("skip")),
            prediction.MALFORMED,
        ),
        (
            "jev",
            _jev_answers(m0=_choice("run"), m1=_choice("skip"), m9=_choice("run")),
            prediction.UNKNOWN,
        ),
    ],
    ids=[
        "jev: a candidate unanswered",
        "jev: not JSON",
        "jev: an option outside run and skip",
        "jev: an answer to no question",
    ],
)
def test_an_unusable_answer_is_a_named_case(
    backend: str, answer: bytes, case: str
) -> None:
    result = prediction.predict(
        REQUEST, environ=_environ(backend), transport=Recorder(answer)
    )

    assert not result.usable
    assert result.case == case
    assert result.selected == ()
    assert result.backend == backend


@pytest.mark.parametrize(
    ("failure", "case"),
    [
        (TimeoutError("timed out"), prediction.TIMEOUT),
        (urllib.error.URLError(TimeoutError("timed out")), prediction.TIMEOUT),
        (
            urllib.error.HTTPError(
                prediction.JEV_URL, 500, "server error", Message(), None
            ),
            prediction.ERROR,
        ),
        (urllib.error.URLError(ConnectionRefusedError()), prediction.ERROR),
    ],
    ids=[
        "a socket timeout",
        "a timeout inside urllib",
        "an HTTP error",
        "no connection",
    ],
)
def test_a_failed_call_is_a_named_case_and_is_not_retried(
    failure: BaseException, case: str
) -> None:
    transport = Recorder(failure)

    result = prediction.predict(REQUEST, environ=_environ("jev"), transport=transport)

    assert result.case == case
    assert len(transport.calls) == 1, "one request, no retry"


def test_no_detail_carries_the_key() -> None:
    """The detail of an unusable prediction goes into local verification records:
    a failed call names its case without the key."""
    failures: list[bytes | BaseException] = [
        b"not json",
        urllib.error.HTTPError(prediction.JEV_URL, 401, KEY, Message(), None),
        urllib.error.URLError(OSError(KEY)),
        OSError(KEY),
    ]
    for failure in failures:
        result = prediction.predict(
            REQUEST, environ=_environ("jev"), transport=Recorder(failure)
        )
        assert KEY not in result.detail, failure
        assert KEY not in repr(result)


def test_claude_codes_own_variable_configures_nothing() -> None:
    """`ANTHROPIC_API_KEY` is how Claude Code logs in; the prediction reads
    its own names only, so a key exported for one never reaches the other."""
    transport = Recorder(_jev_answers(m0=_choice("run"), m1=_choice("skip")))
    result = prediction.predict(
        REQUEST,
        environ=_isolated(ANTHROPIC_API_KEY=KEY, TYPESAFE_API_KEY=KEY),
        transport=transport,
    )

    assert result.case == prediction.UNCONFIGURED
    assert not transport.calls


# --- The Claude Code backend --------------------------------------------------------


@pytest.fixture
def claude_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A `claude` executable on PATH that must never run: `_run_claude` is
    replaced by each test, so no call reaches the subscription."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    claude = bin_dir / "claude"
    claude.write_text("#!/bin/sh\nexit 97\n")
    claude.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return bin_dir


class ClaudeRun:
    """A stand-in for one `claude -p` process: records it, answers as told."""

    def __init__(self, stdout: str = "", returncode: int = 0) -> None:
        self.stdout = stdout or _fixture("claude-code-output.json").decode()
        self.returncode = returncode
        self.calls: list[tuple[list[str], str, dict[str, str]]] = []

    def __call__(self, argv: list[str], prompt: str, environ: Mapping[str, str]) -> Any:
        self.calls.append((argv, prompt, dict(environ)))
        return mock.Mock(returncode=self.returncode, stdout=self.stdout)


def test_claude_code_is_the_default_on_the_operators_login(
    claude_on_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With Claude Code logged in, the prediction needs no key: it runs
    `claude -p` on the subscription, and no API credential in its environment
    can bill the call to an API key instead."""
    run = ClaudeRun()
    monkeypatch.setattr(prediction, "_run_claude", run)
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)

    result = prediction.predict(REQUEST, environ=_isolated(PATH=str(claude_on_path)))

    assert result.backend == "claude-code"
    [(_argv, _prompt, environ)] = run.calls
    assert "ANTHROPIC_API_KEY" not in environ


@pytest.mark.parametrize(
    ("run", "case"),
    [
        (ClaudeRun(returncode=1), prediction.ERROR),
        (
            ClaudeRun('{"is_error": true, "subtype": "error_max_turns"}'),
            prediction.ERROR,
        ),
        (ClaudeRun("not json"), prediction.MALFORMED),
        (ClaudeRun('{"structured_output": {"run": "all"}}'), prediction.MALFORMED),
        (
            ClaudeRun('{"structured_output": {"run": ["backend/tests/test_x.py"]}}'),
            prediction.UNKNOWN,
        ),
    ],
    ids=["a failed process", "an error result", "not JSON", "not a list", "unknown"],
)
def test_an_unusable_claude_code_answer_is_a_named_case(
    claude_on_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    run: ClaudeRun,
    case: str,
) -> None:
    monkeypatch.setattr(prediction, "_run_claude", run)

    result = prediction.predict(REQUEST, environ=_isolated(PATH=str(claude_on_path)))

    assert (result.backend, result.case) == ("claude-code", case)


def test_a_claude_code_run_past_the_deadline_is_a_timeout(
    claude_on_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def hangs(argv: list[str], prompt: str, environ: Mapping[str, str]) -> Any:
        raise subprocess.TimeoutExpired(argv, prediction.TIMEOUT_SECONDS)

    monkeypatch.setattr(prediction, "_run_claude", hangs)

    result = prediction.predict(REQUEST, environ=_isolated(PATH=str(claude_on_path)))

    assert result.case == prediction.TIMEOUT


def test_claude_code_drops_unknown_modules_when_known_candidates_remain() -> None:
    """ADLC keep-list items 1 and 7 (AD-560): unknown paths in a `claude-code`
    structured `run` list are dropped when valid candidates remain, while an
    all-unknown non-empty answer still refuses with `prediction.UNKNOWN`."""
    unknown_only = json.dumps(
        {
            "structured_output": {
                "run": [
                    "tools/dev_tests/test_dev_console_contract.py",
                    "backend/tests/test_missing.py",
                ]
            }
        }
    )
    refused = prediction.parse_claude_code(REQUEST, unknown_only)
    assert not refused.usable
    assert refused.case == prediction.UNKNOWN
    assert refused.selected == ()

    # Refusal control: adding known candidates to the same output shape makes it usable.
    mixed = json.dumps(
        {
            "structured_output": {
                "run": [
                    "backend/tests/test_trackers.py",
                    "tools/dev_tests/test_dev_console_contract.py",
                    "backend/tests/test_projects.py",
                    "backend/tests/test_trackers.py",
                ]
            }
        }
    )
    accepted = prediction.parse_claude_code(REQUEST, mixed)
    assert accepted.usable is True
    assert accepted.case == ""
    assert accepted.selected == (
        "backend/tests/test_projects.py",
        "backend/tests/test_trackers.py",
    )

    empty = prediction.parse_claude_code(
        REQUEST, json.dumps({"structured_output": {"run": []}})
    )
    assert empty.usable is True
    assert empty.case == ""
    assert empty.selected == ()
