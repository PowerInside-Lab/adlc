"""A credential that a failed chooser candidate prints or receives does not
reach the outcome that the specification completion records in `adlc.yml`.

The chooser calls use fake executables and fake HTTP.
"""

from __future__ import annotations

import os
import sys
import urllib.error
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
import yaml

from adlc import chooser, coordination, lead, policy, quota, workspace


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
            "ANTIGRAVITY_CONVERSATION_ID": "parent-conversation",
            "ANTIGRAVITY_APP_DATA_DIR": str(directory / "agy"),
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
    path = root / policy.POLICY_PATH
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


def _at_cutoff(*providers: str) -> quota.Reading:
    """Each named provider's weekly window at 99% used, without extra usage."""
    return quota.parse(
        {name: {"status": "ok", "weekly": {"usedPercent": 99}} for name in providers}
    )


def test_lead_retry_never_spends_a_second_assessment(
    fake_harness: Callable[..., dict[str, str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first valid answer spends the request's one assessment, even
    when the answer selects the fallback. A retry must reuse it."""
    calls = tmp_path / "calls"
    for name, answer in (
        ("codex", "need: insufficient-evidence — The change is missing."),
        ("claude", "need: ordinary — A local change."),
    ):
        fake_harness(
            tmp_path / "bin",
            f"with open({str(calls)!r}, 'a') as f: print({name!r}, file=f)\n"
            f"print({answer!r})",
            name,
        )
    monkeypatch.setenv("PATH", str(tmp_path / "bin"), prepend=os.pathsep)
    path = workspace.workspace_dir(tmp_path, "demo") / coordination.STATE_FILE
    path.parent.mkdir(parents=True)
    saved = coordination.DriverState("demo", str(tmp_path))
    saved.start = {"title": "Update as discussed", "execution_mode": "lead"}
    lead.prepare_start(tmp_path, "demo", saved, orca=None)
    resumed = coordination.DriverState.load(path, "demo", str(tmp_path))
    lead.prepare_start(tmp_path, "demo", resumed, orca=None)
    assert calls.read_text().splitlines() == ["codex"]
    assert resumed.start["lead_assessment"]["source"] == "fallback"
    assert resumed.start["lead_assessment"] == saved.start["lead_assessment"]


def test_chooser_skips_a_harness_at_the_cutoff(
    fake_harness: Callable[..., dict[str, str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AD-606: a chooser on a harness with 1–2% left spent its budget on a
    quota failure. A harness at the cutoff starts no process and takes no
    share of the budget, so the next candidate gets the whole remaining
    budget; with every harness at the cutoff, Jev answers."""
    marker = tmp_path / "claude-called"
    fake_harness(
        tmp_path / "bin",
        f"open({str(marker)!r}, 'w')\nprint('complexity: trivial — x')",
    )
    environ = fake_harness(
        tmp_path / "bin", "print('complexity: standard — an existing owner')", "codex"
    )
    timeouts: list[float] = []
    run = chooser._run
    monkeypatch.setattr(
        chooser,
        "_run",
        lambda argv, child, timeout: (
            timeouts.append(timeout) or run(argv, child, timeout)
        ),
    )

    monkeypatch.setattr(quota, "read", lambda: _at_cutoff("claude"))
    root = _policy_with_choosers(tmp_path / "two", ("claude-code", "codex"))
    answer = chooser.propose(root, "A feature.", environ=environ)
    assert isinstance(answer, chooser.Proposal) and answer.tool == "codex"
    assert not marker.exists()
    assert len(timeouts) == 1 and timeouts[0] > chooser.TIMEOUT_SECONDS / 2
    assert answer.candidate_outcomes[0].startswith("claude-code claude-sonnet-5-5")
    assert "cutoff" in answer.candidate_outcomes[0]

    monkeypatch.setattr(quota, "read", lambda: _at_cutoff("claude", "codex"))
    root = _policy_with_choosers(tmp_path / "three", ("claude-code", "codex", "jev"))
    environ["ADLC_TYPESAFE_KEY"] = "jev-key"
    answer = chooser.propose(
        root,
        "A feature.",
        environ=environ,
        transport=lambda *args, **kwargs: (
            b'{"answers": {"complexity": {"choice": "standard"}}}'
        ),
    )
    assert isinstance(answer, chooser.Proposal) and answer.tool == "jev"
    assert len(timeouts) == 1 and not marker.exists()
