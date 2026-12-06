"""A credential that a failed chooser candidate prints or receives does not
reach the outcome that the specification completion records in `adlc.yml`.

The chooser calls use fake executables and fake HTTP.
"""

from __future__ import annotations

import sys
import urllib.error
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
import yaml

from adlc import chooser, policy


def _no_jev_key(directory: Path) -> dict[str, str]:
    """An environment with no Jev key."""
    return {"XDG_CONFIG_HOME": str(directory / "config")}


@pytest.fixture
def fake_harness(
    fake_model_executable: Callable[[Path, str], Path],
) -> Callable[..., dict[str, str]]:
    """Create each chooser client through the test-local executable permission."""

    def create(directory: Path, body: str, name: str = "claude") -> dict[str, str]:
        fake_model_executable(directory / name, f"#!{sys.executable}\n{body}\n")
        return {
            "PATH": str(directory),
            "CLAUDE_CODE_SESSION_ID": "parent-session",
            "CODEX_THREAD_ID": "parent-thread",
            **_no_jev_key(directory),
        }

    return create


def _policy_with_choosers(root: Path, tools: tuple[str, ...]) -> Path:
    """Copy current policy into `root` with a test's explicit candidate order."""
    from adlc import resources

    candidates = {
        "claude-code": {
            "tool": "claude-code",
            "model": "claude-sonnet-5-5",
            "effort": "medium",
        },
        "codex": {"tool": "codex", "model": "gpt-6.1-sol", "effort": "medium"},
        "jev": {"tool": "jev", "model": "jev-1.13.0"},
    }
    path = policy.policy_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = yaml.safe_load(resources.read_reference("model-policy.yml"))
    body["chooser"] = [candidates[tool] for tool in tools]
    path.write_text(yaml.safe_dump(body, sort_keys=False), encoding="utf-8")
    return root


@pytest.mark.parametrize("failure", ["auth", "quota"])
def test_claude_failure_or_skip_permits_codex_success(
    fake_harness: Callable[..., dict[str, str]],
    tmp_path: Path,
    failure: str,
) -> None:
    """A failed candidate's standard error stays out of the recorded outcome."""
    root = _policy_with_choosers(tmp_path / "policy", ("claude-code", "codex", "jev"))
    marker = tmp_path / "claude-called"
    body = {
        "auth": "import sys; print('credential-sentinel', file=sys.stderr); sys.exit(1)",
        "quota": "import sys; print('usage limit credential-sentinel', file=sys.stderr); sys.exit(2)",
    }[failure]
    fake_harness(tmp_path / "bin", f"open({str(marker)!r}, 'w')\n{body}")
    environ = fake_harness(
        tmp_path / "bin", "print('complexity: standard — an existing owner')", "codex"
    )
    answer = chooser.propose(root, "A feature.", environ=environ)
    assert isinstance(answer, chooser.Proposal) and answer.candidate_outcomes
    assert marker.exists()
    assert "credential-sentinel" not in str(answer)


@pytest.mark.parametrize("failure", ["malformed", "timeout", "authentication", "quota"])
def test_jev_failure_permits_the_next_candidate_after_reordering(
    fake_harness: Callable[..., dict[str, str]],
    tmp_path: Path,
    failure: str,
) -> None:
    """The Jev key and the text of a failed Jev call stay out of the recorded
    outcome."""
    root = _policy_with_choosers(tmp_path / "policy", ("jev", "codex", "claude-code"))
    environ = fake_harness(
        tmp_path / "bin", "print('complexity: standard — an existing owner')", "codex"
    )
    environ["ADLC_TYPESAFE_KEY"] = "credential-sentinel"
    calls: list[float] = []

    def transport(
        url: str, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> bytes:
        calls.append(timeout)
        if failure == "timeout":
            raise TimeoutError("credential-sentinel")
        if failure in ("authentication", "quota"):
            raise urllib.error.HTTPError(
                url,
                401 if failure == "authentication" else 429,
                "credential-sentinel",
                None,
                None,
            )
        return b'{"answers": "credential-sentinel"}'

    answer = chooser.propose(root, "A feature.", environ=environ, transport=transport)
    assert isinstance(answer, chooser.Proposal) and answer.candidate_outcomes
    assert calls
    assert "credential-sentinel" not in str(answer)
