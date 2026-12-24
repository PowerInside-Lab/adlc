"""Keep-list tests for the fail-open remote Git delivery lease (`AD-643`)."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from _repo import write_fixture_test_map
from adlc import (
    affected,
    clock,
    delivery_hold,
    delivery_lease,
    heavy_run,
    merge,
    state,
    verify,
)
from adlc.state import StateError

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _remote_oid(repo: Path, ref: str) -> str:
    ok, oid, _ = delivery_lease._probe_remote(repo, ref)
    assert ok
    return oid


def _host_env(lock_dir: Path) -> dict[str, str]:
    """Environment of a process on the workstation that owns `lock_dir`."""
    env = {
        **os.environ,
        "PYTHONPATH": str(SRC_ROOT),
        heavy_run.DIRECTORY_VARIABLE: str(lock_dir),
    }
    env.pop(heavy_run.HOLDER_VARIABLE, None)
    return env


#: Bound for a stuck process. One fixture merge makes about 700 Git calls and
#: took 97 s on a workstation with other test runs.
STUCK_SECONDS = 240


def _wait_until(condition: Callable[[], Any], what: str) -> None:
    deadline = time.monotonic() + STUCK_SECONDS
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting until {what}")


def _slot_events(lock_dir: Path, event: str) -> list[dict[str, Any]]:
    path = lock_dir / "heavy-run-history.jsonl"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").split("\n")[:-1]
    return [row for row in map(json.loads, lines) if row["event"] == event]


def _merge_gave_up_slot(lock_dir: Path) -> bool:
    return any(
        row["command"] == "./adlc merge" for row in _slot_events(lock_dir, "released")
    )


def _tickets(lock_dir: Path) -> int:
    return len(list((lock_dir / "heavy-run-tickets").glob("*.json")))


def _spawn_local_command(
    tmp_path: Path, lock_dir: Path, name: str
) -> tuple[subprocess.Popen[str], Path]:
    """Run a local command that needs the slot and keeps it until its file exists."""
    release = tmp_path / name
    code = (
        "import pathlib, sys, time\n"
        "end = time.time() + float(sys.argv[2])\n"
        "while not pathlib.Path(sys.argv[1]).exists() and time.time() < end:\n"
        "    time.sleep(0.02)\n"
    )
    command = [sys.executable, "-c", code, str(release), str(2 * STUCK_SECONDS)]
    return (
        subprocess.Popen(
            [sys.executable, "-m", "adlc.heavy_run", "--", *command],
            env=_host_env(lock_dir),
            text=True,
        ),
        release,
    )


def _make_bare_and_two_clones(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Create one bare `origin` and two independent clones simulating separate hosts."""
    bare = tmp_path / "origin.git"
    subprocess.run(
        ["git", "init", "--bare", "--initial-branch=main", str(bare)],
        check=True,
        capture_output=True,
    )
    clone_a = tmp_path / "host-a"
    clone_b = tmp_path / "host-b"
    subprocess.run(
        ["git", "clone", str(bare), str(clone_a)], check=True, capture_output=True
    )
    for key, value in (("user.name", "Host A"), ("user.email", "a@example.com")):
        _git(clone_a, "config", key, value)
    (clone_a / "README.md").write_text("seed\n", encoding="utf-8")
    _git(clone_a, "add", "README.md")
    _git(clone_a, "commit", "-qm", "initial")
    _git(clone_a, "push", "-qu", "origin", "main")
    subprocess.run(
        ["git", "clone", str(bare), str(clone_b)], check=True, capture_output=True
    )
    for key, value in (("user.name", "Host B"), ("user.email", "b@example.com")):
        _git(clone_b, "config", key, value)
    return bare, clone_a, clone_b


def _install_reject_lease_hook(bare: Path) -> Path:
    hook = bare / "hooks" / "pre-receive"
    hook.write_text(
        "#!/bin/sh\n"
        "while read old new ref; do\n"
        '  case "$ref" in\n'
        '    refs/adlc/delivery-lease/*) echo "delivery leases disallowed" >&2; exit 1 ;;\n'
        "  esac\n"
        "done\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)
    return hook


def _spawn_lease_waiter(
    tmp_path: Path,
    clone: Path,
    slug: str,
    target_ref: str,
    *,
    poll_interval: float = 0.05,
    report_seconds: float = 0.05,
) -> subprocess.Popen[str]:
    """Run a second independent process acquiring the remote lease (simulating a second host)."""
    script = tmp_path / f"waiter_{slug}.py"
    script.write_text(
        "import json, pathlib, sys, time\n"
        "from adlc import delivery_lease\n"
        "root = pathlib.Path(sys.argv[1])\n"
        "slug = sys.argv[2]\n"
        "target = sys.argv[3]\n"
        "delivery_lease.POLL_INTERVAL_SECONDS = float(sys.argv[4])\n"
        "delivery_lease.REPORT_SECONDS = float(sys.argv[5])\n"
        "with delivery_lease.held(root, slug, target) as handle:\n"
        "    acquired = time.monotonic()\n"
        "    ok, oid, _ = delivery_lease._probe_remote(root, handle.ref)\n"
        "    out = {\n"
        "        'active': handle.active,\n"
        "        'fail_open': handle.fail_open,\n"
        "        'held_oid': handle.held_oid,\n"
        "        'remote_oid': oid if ok else '',\n"
        "        'acquired': acquired,\n"
        "    }\n"
        "print(json.dumps(out))\n",
        encoding="utf-8",
    )
    env = _host_env(tmp_path / f"heavy-{slug}")
    return subprocess.Popen(
        [
            sys.executable,
            str(script),
            str(clone),
            slug,
            target_ref,
            str(poll_interval),
            str(report_seconds),
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_heartbeat_renewal_sustains_hold_past_ttl_while_waiter_queues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 7 (`AD-643`): background heartbeat renews the remote
    lease via atomic CAS past one TTL while keeping a second host queued."""
    bare, clone_a, clone_b = _make_bare_and_two_clones(tmp_path)
    monkeypatch.setattr(delivery_lease, "LEASE_TTL_SECONDS", 1.5)
    monkeypatch.setattr(delivery_lease, "HEARTBEAT_INTERVAL_SECONDS", 0.35)
    monkeypatch.setattr(delivery_lease, "POLL_INTERVAL_SECONDS", 0.08)

    ref = delivery_lease.lease_ref("main")
    waiter: subprocess.Popen[str] | None = None
    try:
        with delivery_lease.held(clone_a, "holder", "main") as ha:
            initial_oid = ha.held_oid
            initial_lease_id = ha.lease_id
            waiter = _spawn_lease_waiter(
                tmp_path, clone_b, "waiter", "main", poll_interval=0.08
            )
            # Hold past one full TTL so multiple heartbeats renew the lease.
            time.sleep(2.2)
            assert waiter.poll() is None
            assert ha.renewals >= 2
            # A heartbeat can advance the ref between reads. Inspect one
            # published renewal in the bare repository that received it.
            remote_oid = _remote_oid(clone_a, ref)
            assert remote_oid != initial_oid
            status, record, _ = delivery_lease._read_remote_lease(
                bare, ref, remote_oid
            )
            assert status == "valid" and record is not None
            assert record.lease_id == initial_lease_id
            assert record.slug == "holder"
            assert record.expires_at_utc > clock.utc_now()
            a_released_at = time.monotonic()
        stdout, stderr = waiter.communicate(timeout=15)
        assert waiter.returncode == 0, stderr
        payload = json.loads(stdout.strip().splitlines()[-1])
        assert payload["active"] is True
        assert payload["acquired"] >= a_released_at
    finally:
        if waiter is not None and waiter.poll() is None:
            waiter.kill()
            waiter.wait(timeout=10)

    assert _remote_oid(clone_a, ref) == ""


def test_expired_and_malformed_remote_leases_self_heal_via_cas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list items 5 and 7 (`AD-643`): expired (`SIGKILL`) and malformed
    remote leases reclaim atomically without manual ref deletion; controls prove
    an unexpired valid lease is respected, and a failed local read reclaims neither."""
    _, clone_a, clone_b = _make_bare_and_two_clones(tmp_path)
    ref = delivery_lease.lease_ref("main")
    real_git = delivery_lease._git

    def refused_after_a_failed_read() -> bool:
        reads: list[str] = []

        def git(root: Path, *args: str, **kwargs: Any) -> Any:
            if args[0] != "show":
                return real_git(root, *args, **kwargs)
            reads.append(args[0])
            return subprocess.CompletedProcess(args, 128, b"", b"")

        with monkeypatch.context() as failing:
            failing.setattr(delivery_lease, "_git", git)
            handle, _ = delivery_lease._try_acquire(clone_a, "blind", "main")
        assert reads == ["show"]
        return handle is None

    # 1. Expired lease commit (simulating a SIGKILL holder) self-heals via CAS.
    past = clock.utc_now() - timedelta(minutes=10)
    expired_record = delivery_lease.LeaseRecord(
        version=1,
        target="main",
        lease_id="dead-holder-id",
        slug="crashed-feature",
        host="dead-host",
        pid=99999,
        acquired_at=delivery_lease._format_utc(past - timedelta(minutes=5)),
        renewed_at=delivery_lease._format_utc(past - timedelta(minutes=5)),
        ttl_seconds=300.0,
        expires_at=delivery_lease._format_utc(past),
        expires_at_utc=past,
    )
    expired_oid = delivery_lease._create_lease_commit(clone_b, expired_record)
    assert expired_oid is not None
    outcome, _, _ = delivery_lease._cas_push(clone_b, ref, expired_oid, "")
    assert outcome == "ok"

    with delivery_lease.held(clone_a, "healthy-a", "main") as ha:
        assert ha.active and not ha.fail_open
        assert ha.held_oid != expired_oid
        assert _remote_oid(clone_a, ref) == ha.held_oid
    assert _remote_oid(clone_a, ref) == ""

    # 2. Malformed remote lease commit (corrupt JSON) self-heals via CAS.
    bad_blob = subprocess.check_output(
        ["git", "-C", str(clone_b), "hash-object", "-w", "--stdin"],
        input=b"not-valid-json{{{",
    ).decode().strip()
    bad_tree = subprocess.check_output(
        ["git", "-C", str(clone_b), "mktree"],
        input=f"100644 blob {bad_blob}\tlease.json\n".encode(),
    ).decode().strip()
    bad_commit = subprocess.check_output(
        ["git", "-C", str(clone_b), "commit-tree", bad_tree, "-m", "corrupt"],
        env={**os.environ, **delivery_lease._COMMIT_ENV},
    ).decode().strip()
    outcome, _, _ = delivery_lease._cas_push(clone_b, ref, bad_commit, "")
    assert outcome == "ok"
    assert refused_after_a_failed_read()
    assert _remote_oid(clone_a, ref) == bad_commit

    with delivery_lease.held(clone_a, "healthy-b", "main") as hb:
        assert hb.active and not hb.fail_open
        assert hb.held_oid != bad_commit
        assert _remote_oid(clone_a, ref) == hb.held_oid
    assert _remote_oid(clone_a, ref) == ""

    # 3. Refusal-proof control: an unexpired valid lease is NOT overwritten; budget expires cleanly.
    future = clock.utc_now() + timedelta(minutes=5)
    valid_record = delivery_lease.LeaseRecord(
        version=1,
        target="main",
        lease_id="live-holder-id",
        slug="active-feature",
        host="live-host",
        pid=4242,
        acquired_at=delivery_lease._format_utc(clock.utc_now()),
        renewed_at=delivery_lease._format_utc(clock.utc_now()),
        ttl_seconds=300.0,
        expires_at=delivery_lease._format_utc(future),
        expires_at_utc=future,
    )
    valid_oid = delivery_lease._create_lease_commit(clone_b, valid_record)
    assert valid_oid is not None
    outcome, _, _ = delivery_lease._cas_push(clone_b, ref, valid_oid, "")
    assert outcome == "ok"

    assert refused_after_a_failed_read()
    assert _remote_oid(clone_a, ref) == valid_oid
    handle, _ = delivery_lease._try_acquire(clone_a, "reader", "main")
    assert handle is None
    assert _remote_oid(clone_a, ref) == valid_oid

    monkeypatch.setattr(delivery_lease, "ACQUISITION_SECONDS", 0)
    monkeypatch.setattr(delivery_lease, "POLL_INTERVAL_SECONDS", 0.05)
    with pytest.raises(heavy_run.AcquisitionExpired):
        with delivery_lease.held(clone_a, "blocked-waiter", "main"):
            raise AssertionError("must not acquire over an unexpired lease")
    assert _remote_oid(clone_a, ref) == valid_oid


def _empty_suites() -> dict[str, dict[str, Any]]:
    return {
        name: {
            "mode": "bounded",
            "new": {},
            "retained": {},
            "pending": 0,
            "total": 0,
            "deferred": False,
        }
        for name in ("adlc", "unit", "integration")
    }


def _configure_origin_for_merge(bare: Path, seed_clone: Path) -> None:
    write_fixture_test_map(
        seed_clone,
        config_overrides={"workflow": {"unattended_merge": True}},
    )
    cfg_path = seed_clone / ".adlc" / "config.yml"
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    cfg.pop("checks", None)
    cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    (seed_clone / ".gitignore").write_text(
        ".driver.json\n.driver.lock\n.adlc-locks/\n.adlc/local/\n", encoding="utf-8"
    )
    _git(seed_clone, "add", ".adlc", ".gitignore")
    _git(seed_clone, "commit", "-qm", "configure adlc")
    _git(seed_clone, "push", "-q", "origin", "main")


def _add_closed_feature_worktree(
    clone: Path,
    wt_path: Path,
    *,
    slug: str,
    file_name: str,
    file_content: str,
    stops_entry: str = "no-stops",
) -> Path:
    _git(clone, "fetch", "-q", "origin")
    _git(clone, "worktree", "add", "-b", slug, str(wt_path), "origin/main")
    base_sha = _git(wt_path, "rev-parse", "HEAD")
    (wt_path / file_name).write_text(file_content, encoding="utf-8")
    _git(wt_path, "add", file_name)
    _git(wt_path, "commit", "-qm", f"implement {slug}")
    code_sha = _git(wt_path, "rev-parse", "HEAD")
    code_tree = affected.tree_hash(wt_path, slug)

    ws = state.create(wt_path, slug, "2026-12-15T10:00:00Z")
    ws.state.update(
        branch=slug,
        title=f"Feature {slug}",
        risk="low",
        stage="close",
        status="closed",
        complexity="standard",
        base_commit=base_sha,
        base_branch="main",
        workflow={"route": "direct", "stops": stops_entry},
        history=[
            {
                "seq": 1,
                "stage": "specification",
                "tool": "antigravity",
                "model": "gemini-4-neon",
                "provider": "google",
                "effort": "high",
                "started": "2026-12-15T10:00:00Z",
                "finished": "2026-12-15T10:05:00Z",
                "base_commit": base_sha,
                "verdict": "complete",
                "notes": "spec",
            },
            {
                "seq": 2,
                "stage": "implement",
                "phases": ["ph1-feature"],
                "tool": "antigravity",
                "model": "gemini-4-neon",
                "provider": "google",
                "effort": "high",
                "started": "2026-12-15T10:05:00Z",
                "finished": "2026-12-15T10:10:00Z",
                "base_commit": base_sha,
                "verdict": "done",
                "notes": "impl",
            },
            {
                "seq": 3,
                "stage": "code-review",
                "phases": ["ph1-feature"],
                "tool": "codex",
                "model": "gpt-6.3-astra",
                "provider": "openai",
                "effort": "high",
                "started": "2026-12-15T10:10:00Z",
                "finished": "2026-12-15T10:12:00Z",
                "base_commit": code_sha,
                "verdict": "ship",
                "notes": "ok",
                "reviewed_sha": code_sha,
                "reviewed_tree": code_tree,
                "review": f"docs/features/{slug}/code-review.md",
                "findings": [],
            },
            {
                "seq": 4,
                "stage": "close",
                "tool": "antigravity",
                "model": "gemini-4-neon",
                "provider": "google",
                "effort": "high",
                "started": "2026-12-15T10:12:00Z",
                "finished": "2026-12-15T10:15:00Z",
                "verdict": "closed",
                "notes": "closed",
                "base_commit": code_sha,
            },
        ],
    )
    ws.directory.mkdir(parents=True, exist_ok=True)
    (ws.directory / "retrospective.md").write_text(
        "# Retrospective\n\n## Summary\n\nDone.\n", encoding="utf-8"
    )
    (ws.directory / "code-review.md").write_text(
        "# Code review\n\n## Findings\n\nNone.\n\n## Verdict\n\nship\n",
        encoding="utf-8",
    )
    ws.state["documents"]["retrospective"] = f"docs/features/{slug}/retrospective.md"
    state.save(ws)
    _git(wt_path, "add", "docs/features")
    _git(wt_path, "commit", "-qm", f"close {slug}")
    return wt_path


def _stub_fast_merge_checks(monkeypatch: pytest.MonkeyPatch, on_verify=None) -> list[str]:
    calls: list[str] = []

    def fake_merge_run(checkout: Path, slug: str, target: str) -> verify.Report:
        verify.admit_delivery()
        calls.append(f"{slug}:{target}")
        if on_verify is not None:
            on_verify(checkout, slug, target)
        tree = affected.tree_hash(checkout, slug)
        return verify.Report(
            [],
            merge._rev(checkout, "HEAD"),
            "2026-12-15T10:20:00Z",
            [],
            tree_before=tree,
            tree_after=tree,
            test_group="adlc",
            selection_mode="reach",
            reused_from=1,
            scope="final",
            final_result="passed",
            suites=_empty_suites(),
        )

    monkeypatch.setattr(merge, "_candidate_record_problems", lambda checkout, s: [])
    monkeypatch.setattr(merge, "_merge_run", fake_merge_run)
    monkeypatch.setattr(merge, "_final_evidence_matches", lambda *a, **kw: True)
    monkeypatch.setattr(verify, "has_delivery_policy", lambda *a, **kw: True)
    monkeypatch.setattr(
        merge,
        "_prepare_in_candidate",
        lambda checkout, s, before, continuation="", **kw: (
            merge._deliver(state.load(checkout, s), continuation, **kw)
            if kw else merge.prepare(
                state.load(checkout, s), continuation=continuation, candidate=True
            )
        ),
    )
    return calls


def _spawn_merge(
    tmp_path: Path, worktree: Path, slug: str, lock_dir: Path, entry: str = "deliver"
) -> subprocess.Popen[str]:
    """Deliver `slug` in a second process that simulates another workstation."""
    script = tmp_path / f"merge_{slug}.py"
    script.write_text(
        "import json, pathlib, sys\n"
        "from adlc import affected, delivery_lease, merge, state, verify\n"
        "root = pathlib.Path(sys.argv[1])\n"
        "slug = sys.argv[2]\n"
        "suites = json.loads(sys.argv[3])\n"
        "delivery_lease.POLL_INTERVAL_SECONDS = 0.05\n"
        "merge._candidate_record_problems = lambda checkout, s: []\n"
        "verify.has_delivery_policy = lambda *a, **kw: True\n"
        "def _run(checkout, s, target):\n"
        "    verify.admit_delivery()\n"
        "    t = affected.tree_hash(checkout, s)\n"
        "    return verify.Report(\n"
        "        [], merge._rev(checkout, 'HEAD'), '2026-12-15T10:20:00Z', [],\n"
        "        tree_before=t, tree_after=t, test_group='adlc', selection_mode='reach',\n"
        "        reused_from=1, scope='final', final_result='passed', suites=suites,\n"
        "    )\n"
        "merge._merge_run = _run\n"
        "merge._final_evidence_matches = lambda *a, **kw: True\n"
        "merge._prepare_in_candidate = lambda checkout, s, before, continuation='', **kw: merge._deliver(\n"
        "    state.load(checkout, s), continuation, **kw,\n"
        ")\n"
        "ws = state.load(root, slug)\n"
        "out = merge.deliver(ws) if sys.argv[4] == 'deliver' else merge.execute(ws, summary='Deliver')\n"
        "print(json.dumps({'type': type(out).__name__, 'attempts': out.attempts, 'merge_commit': getattr(out, 'merge_commit', ''), 'problems': list(getattr(out, 'problems', ()))}))\n",
        encoding="utf-8",
    )
    return subprocess.Popen(
        [
            sys.executable,
            str(script),
            str(worktree),
            slug,
            json.dumps(_empty_suites()),
            entry,
        ],
        env=_host_env(lock_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _merge_result(proc: subprocess.Popen[str]) -> dict[str, Any]:
    stdout, stderr = proc.communicate(timeout=STUCK_SECONDS)
    assert proc.returncode == 0, stderr
    return json.loads(stdout.strip().splitlines()[-1])


def _is_flock_held(lock_dir: Path) -> bool:
    lock_file = lock_dir / "heavy-run.lock"
    if not lock_file.exists():
        return False
    with lock_file.open("a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        else:
            fcntl.flock(handle, fcntl.LOCK_UN)
            return False


@pytest.mark.parametrize("entry", ["deliver", "execute"])
def test_other_work_can_finish_during_selection_and_only_fresh_checks_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str,
) -> None:
    """AD-726. A ready peer can push before our first test, forcing a new selection."""
    bare, clone_a, clone_b = _make_bare_and_two_clones(tmp_path)
    _configure_origin_for_merge(bare, clone_a)
    feature = _add_closed_feature_worktree(
        clone_a, tmp_path / "wt-a", slug="feat-a", file_name="a.py", file_content="A = 1\n"
    )
    peer = _add_closed_feature_worktree(
        clone_b, tmp_path / "wt-b", slug="feat-b", file_name="b.py", file_content="B = 2\n"
    )
    local = tmp_path / "heavy-a"
    monkeypatch.setenv(heavy_run.DIRECTORY_VARIABLE, str(local))
    monkeypatch.delenv(heavy_run.HOLDER_VARIABLE, raising=False)
    ref = delivery_lease.lease_ref("main")
    prior = _git(bare, "rev-parse", "main")
    landed: list[str] = []
    prepared: list[str] = []
    tested: list[str] = []
    original = merge._merge_run
    match = merge._final_evidence_matches
    acquire = delivery_lease._try_acquire
    changed_settings = False

    def acquire_lease(*args: Any, **kwargs: Any) -> Any:
        nonlocal changed_settings
        result = acquire(*args, **kwargs)
        if entry == "execute" and len(prepared) == 2:
            # Even with the new target unchanged, a different execution
            # environment must force fresh preparation outside the slot.
            monkeypatch.setenv("PYTHONHASHSEED", "1" if os.getenv("PYTHONHASHSEED") != "1" else "2")
            changed_settings = True
        return result

    monkeypatch.setattr(delivery_lease, "_try_acquire", acquire_lease)
    # The fixture has no launcher. Continue in-process with the same invocation,
    # but use the real preparation, admission, recording and publication paths.
    _stub_fast_merge_checks(monkeypatch)
    monkeypatch.setattr(merge, "_merge_run", original)
    monkeypatch.setattr(merge, "_final_evidence_matches", match)
    monkeypatch.setattr(
        verify, "run_check", lambda name, command, *a, **kw: verify.Check(name, " ".join(command))
    )
    prepare_cases = verify.prepare_selected_cases
    run_cases = verify.run_selected_cases

    def prepare(*args: Any, **kwargs: Any) -> verify.PreparedCases:
        assert not _is_flock_held(local)
        assert not _remote_oid(clone_a, ref)
        with heavy_run.held("peer tests", "local-peer"):
            assert _is_flock_held(local)
        cases = prepare_cases(*args, **kwargs)
        prepared.append(cases.decision.baseline)
        if not landed:
            proc = _spawn_merge(tmp_path, peer, "feat-b", tmp_path / "heavy-b")
            landed.append(_merge_result(proc)["merge_commit"])
            assert landed[0] == _git(bare, "rev-parse", "main")
        return cases

    def run_checks(*args: Any, **kwargs: Any) -> tuple[dict, str, list]:
        assert _is_flock_held(local) and _remote_oid(clone_a, ref)
        holder = json.loads(heavy_run.lock_path().read_text())
        assert holder["progress"]["operation"] in heavy_run._progress_description(holder)
        tested.append(kwargs["prepared"].decision.baseline)
        return run_cases(*args, **kwargs)

    monkeypatch.setattr(verify, "prepare_selected_cases", prepare)
    monkeypatch.setattr(verify, "run_selected_cases", run_checks)
    ws = state.load(feature, "feat-a")
    result = merge.deliver(ws) if entry == "deliver" else merge.execute(ws, summary="Deliver")
    assert isinstance(result, merge.Executed)
    assert changed_settings == (entry == "execute")
    assert prepared == [prior, *landed, *(landed if changed_settings else [])]
    assert tested == landed
    assert result.merge_commit == _git(bare, "rev-parse", "main")
    assert merge._is_ancestor(clone_a, landed[0], result.merge_commit)
    assert not _is_flock_held(local) and not _remote_oid(clone_a, ref)


def test_two_host_concurrent_merge_deliver_serializes_without_starvation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 7 (`AD-643`): two independent clones (separate
    workstation `heavy_run` dirs) serialize via the remote lease; Host B never
    holds its local `heavy_run` while polling and lands in 1 attempt on Host A's push."""
    bare, clone_a, clone_b = _make_bare_and_two_clones(tmp_path)
    _configure_origin_for_merge(bare, clone_a)
    wt_a = _add_closed_feature_worktree(
        clone_a,
        tmp_path / "wt-a",
        slug="feat-a",
        file_name="a.py",
        file_content="A = 1\n",
    )
    wt_b = _add_closed_feature_worktree(
        clone_b,
        tmp_path / "wt-b",
        slug="feat-b",
        file_name="b.py",
        file_content="B = 2\n",
    )

    lock_a = tmp_path / "heavy-a"
    lock_b = tmp_path / "heavy-b"
    monkeypatch.setenv(heavy_run.DIRECTORY_VARIABLE, str(lock_a))
    monkeypatch.delenv(heavy_run.HOLDER_VARIABLE, raising=False)
    monkeypatch.setattr(delivery_lease, "POLL_INTERVAL_SECONDS", 0.05)

    ref = delivery_lease.lease_ref("main")
    lease_states: dict[str, bool] = {}
    proc_b_holder: list[subprocess.Popen[str]] = []

    def on_verify_a(checkout: Path, slug: str, target: str) -> None:
        lease_states["verify"] = bool(_remote_oid(clone_a, ref))
        if proc_b_holder:
            return
        proc_b = _spawn_merge(tmp_path, wt_b, "feat-b", lock_b)
        proc_b_holder.append(proc_b)
        # Host B must wait for `origin` without its local `heavy_run`.
        _wait_until(
            lambda: _merge_gave_up_slot(lock_b) and not _is_flock_held(lock_b),
            "Host B gives up its slot",
        )
        assert proc_b.poll() is None
        assert not _is_flock_held(lock_b)

    _stub_fast_merge_checks(monkeypatch, on_verify=on_verify_a)
    real_push = merge._push
    real_complete = merge.complete

    def spy_push(root: Path, sha: str, branch: str, recovery: str) -> str:
        if branch == "main":
            lease_states["push-main"] = bool(_remote_oid(clone_a, ref))
        return real_push(root, sha, branch, recovery)

    def spy_complete(ws: state.Workspace, *, summary: str) -> list[str]:
        lease_states["post-completion-heavy"] = _is_flock_held(lock_a)
        return real_complete(ws, summary=summary)

    monkeypatch.setattr(merge, "_push", spy_push)
    monkeypatch.setattr(merge, "complete", spy_complete)

    try:
        res_a = merge.deliver(state.load(wt_a, "feat-a"))
        assert isinstance(res_a, merge.Executed)
        assert res_a.attempts == 1
        assert lease_states["verify"] is True
        assert lease_states["push-main"] is True
        assert lease_states["post-completion-heavy"] is False

        assert len(proc_b_holder) == 1
        payload_b = _merge_result(proc_b_holder[0])
        assert payload_b["type"] == "Executed", payload_b
        assert payload_b["attempts"] == 1
        _git(clone_a, "fetch", "-q", "origin")
        remote_main = _git(clone_a, "rev-parse", "origin/main")
        assert payload_b["merge_commit"] == remote_main
        assert merge._is_ancestor(clone_a, res_a.merge_commit, remote_main)
        assert _remote_oid(clone_a, ref) == ""
    finally:
        for proc in proc_b_holder:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)


@pytest.mark.parametrize("entry", ["deliver", "execute"])
def test_locally_busy_host_leaves_the_branch_to_a_ready_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """ADLC keep-list items 1 and 7 (`AD-716`): a merge that waits for its own
    host's slot reserves nothing, so a ready host delivers first; the waiting
    merge then delivers a candidate that contains that delivery."""
    bare, clone_a, clone_b = _make_bare_and_two_clones(tmp_path)
    _configure_origin_for_merge(bare, clone_a)
    wt_a = _add_closed_feature_worktree(
        clone_a, tmp_path / "wt-a", slug="feat-a", file_name="a.py", file_content="A = 1\n"
    )
    wt_b = _add_closed_feature_worktree(
        clone_b, tmp_path / "wt-b", slug="feat-b", file_name="b.py", file_content="B = 2\n"
    )
    lock_a = tmp_path / "heavy-a"
    monkeypatch.setenv(heavy_run.DIRECTORY_VARIABLE, str(tmp_path / "heavy-b"))
    monkeypatch.delenv(heavy_run.HOLDER_VARIABLE, raising=False)
    # Without the reservation-free wait of A, B fails here instead of hanging.
    monkeypatch.setattr(delivery_lease, "ACQUISITION_SECONDS", 5)
    monkeypatch.setattr(delivery_lease, "POLL_INTERVAL_SECONDS", 0.05)
    _stub_fast_merge_checks(monkeypatch)
    ref = delivery_lease.lease_ref("main")

    local, release_local = _spawn_local_command(tmp_path, lock_a, "local-done")
    procs = [local]
    try:
        _wait_until(lambda: _slot_events(lock_a, "acquired"), "A is locally busy")
        merge_a = _spawn_merge(tmp_path, wt_a, "feat-a", lock_a, entry)
        procs.append(merge_a)
        _wait_until(lambda: _tickets(lock_a) == 1, "the merge of A joins its line")

        delivered_b = merge.deliver(state.load(wt_b, "feat-b"))
        assert isinstance(delivered_b, merge.Executed), delivered_b
        assert delivered_b.attempts == 1
        assert merge_a.poll() is None
        assert _remote_oid(clone_b, ref) == ""

        release_local.touch()
        payload_a = _merge_result(merge_a)
        assert payload_a["type"] == "Executed", payload_a
        assert payload_a["attempts"] == 1
        _git(clone_a, "fetch", "-q", "origin")
        assert payload_a["merge_commit"] == _git(clone_a, "rev-parse", "origin/main")
        assert merge._is_ancestor(
            clone_a, delivered_b.merge_commit, payload_a["merge_commit"]
        )
        assert _remote_oid(clone_a, ref) == ""
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)


def test_merge_refused_by_a_busy_branch_frees_its_slot_and_keeps_its_place(
    tmp_path: Path,
) -> None:
    """ADLC keep-list item 7 (`AD-695`, `AD-716`): while another host holds the
    branch, a local command gets the slot of the waiting merge; after the branch
    is free, the merge runs before a command that joined the line after it."""
    bare, clone_a, clone_b = _make_bare_and_two_clones(tmp_path)
    _configure_origin_for_merge(bare, clone_a)
    wt_a = _add_closed_feature_worktree(
        clone_a, tmp_path / "wt-a", slug="feat-a", file_name="a.py", file_content="A = 1\n"
    )
    lock_a = tmp_path / "heavy-a"
    ref = delivery_lease.lease_ref("main")
    lease_b, _ = delivery_lease._try_acquire(clone_b, "feat-b", "main")
    assert lease_b is not None and lease_b.active

    procs: list[subprocess.Popen[str]] = []
    try:
        merge_a = _spawn_merge(tmp_path, wt_a, "feat-a", lock_a)
        procs.append(merge_a)
        _wait_until(lambda: _merge_gave_up_slot(lock_a), "the merge gives up its slot")

        first, release_first = _spawn_local_command(tmp_path, lock_a, "first-done")
        procs.append(first)
        _wait_until(lambda: len(_slot_events(lock_a, "acquired")) == 2, "the slot is used")
        assert merge_a.poll() is None

        second, release_second = _spawn_local_command(tmp_path, lock_a, "second-done")
        procs.append(second)
        release_second.touch()
        _wait_until(lambda: _tickets(lock_a) == 1, "the second command joins the line")
        lease_b.release()
        assert _remote_oid(clone_a, ref) == ""
        _wait_until(lambda: _tickets(lock_a) == 2, "the merge returns to the line")

        release_first.touch()
        assert _merge_result(merge_a)["type"] == "Executed"
        assert second.wait(timeout=STUCK_SECONDS) == 0
        order = [row["pid"] for row in _slot_events(lock_a, "acquired")]
        assert order == [merge_a.pid, first.pid, merge_a.pid, second.pid]
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)


def test_lost_lease_fencing_prevents_stomp_and_refreshes_preserving_saved_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 7 (`AD-643`): if Host A loses its remote lease during
    verification to Host B, Host A does not push under Host B's lease and does not
    delete Host B's lease, then refreshes cleanly within MAX_CANDIDATE_ATTEMPTS
    while preserving saved `go`."""
    bare, clone_a, clone_b = _make_bare_and_two_clones(tmp_path)
    _configure_origin_for_merge(bare, clone_a)
    wt_a = _add_closed_feature_worktree(
        clone_a,
        tmp_path / "wt-a",
        slug="feat-a",
        file_name="a.py",
        file_content="A = 1\n",
        stops_entry="end-only",
    )

    monkeypatch.setenv(heavy_run.DIRECTORY_VARIABLE, str(tmp_path / "heavy-a"))
    monkeypatch.delenv(heavy_run.HOLDER_VARIABLE, raising=False)
    monkeypatch.setattr(delivery_lease, "POLL_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(delivery_lease, "HEARTBEAT_INTERVAL_SECONDS", 60)

    # Record explicit attended `go` grant before running delivery.
    proposal = merge.deliver(state.load(wt_a, "feat-a"))
    assert isinstance(proposal, merge.Prepared)
    assert proposal.eligible
    merge.answer(
        state.load(wt_a, "feat-a"),
        prepared=proposal.proposal,
        answer="go",
        reason="",
        summary="Deliver feat-a cleanly",
    )

    ref = delivery_lease.lease_ref("main")
    stolen: dict[str, Any] = {
        "done": False,
        "oid_b": "",
        "oid_before_b_push": "",
        "b_deleted": False,
        "pushed_b": "",
        "stomped": False,
    }
    host_b_thread: list[threading.Thread] = []

    def on_verify_a(checkout: Path, slug: str, target: str) -> None:
        if stolen["done"]:
            return
        stolen["done"] = True
        oid_a = _remote_oid(clone_a, ref)
        assert oid_a != ""
        # Host B atomically steals the lease (simulating Host A stalling past TTL).
        future = clock.utc_now() + timedelta(minutes=5)
        b_rec = delivery_lease.LeaseRecord(
            version=1,
            target="main",
            lease_id="host-b-active-lease",
            slug="host-b-feat",
            host="host-b",
            pid=7777,
            acquired_at=delivery_lease._format_utc(clock.utc_now()),
            renewed_at=delivery_lease._format_utc(clock.utc_now()),
            ttl_seconds=300.0,
            expires_at=delivery_lease._format_utc(future),
            expires_at_utc=future,
        )
        oid_b = delivery_lease._create_lease_commit(clone_b, b_rec)
        assert oid_b is not None
        outcome, _, _ = delivery_lease._cas_push(clone_b, ref, oid_b, oid_a)
        assert outcome == "ok"
        stolen["oid_b"] = oid_b

        def finish_host_b() -> None:
            time.sleep(0.25)
            # Record observed remote state so the main thread asserts it after join.
            stolen["oid_before_b_push"] = _remote_oid(clone_b, ref)
            _git(clone_b, "fetch", "-q", "origin")
            _git(clone_b, "reset", "--hard", "origin/main")
            (clone_b / "from_host_b.py").write_text("B = 99\n", encoding="utf-8")
            _git(clone_b, "add", "from_host_b.py")
            _git(clone_b, "commit", "-qm", "host b landing")
            _git(clone_b, "push", "-q", "origin", "main")
            stolen["pushed_b"] = _git(clone_b, "rev-parse", "HEAD")
            deleted, _ = delivery_lease._cas_delete(clone_b, ref, oid_b)
            stolen["b_deleted"] = deleted

        t = threading.Thread(target=finish_host_b)
        host_b_thread.append(t)
        t.start()

    _stub_fast_merge_checks(monkeypatch, on_verify=on_verify_a)
    real_push = merge._push

    def spy_push(root: Path, sha: str, branch: str, recovery: str) -> str:
        if branch == "main" and stolen["oid_b"] and _remote_oid(clone_a, ref) == stolen["oid_b"]:
            stolen["stomped"] = True
        return real_push(root, sha, branch, recovery)

    monkeypatch.setattr(merge, "_push", spy_push)

    delivered = merge.deliver(state.load(wt_a, "feat-a"))
    for t in host_b_thread:
        t.join(timeout=15)

    assert stolen["oid_before_b_push"] == stolen["oid_b"]
    assert stolen["b_deleted"] is True
    assert stolen["stomped"] is False
    assert isinstance(delivered, merge.Executed)
    assert delivered.attempts == 2
    assert delivered.attempts <= merge.MAX_CANDIDATE_ATTEMPTS
    _git(clone_a, "fetch", "-q", "origin")
    remote_main = _git(clone_a, "rev-parse", "origin/main")
    assert delivered.merge_commit == remote_main
    assert merge._is_ancestor(clone_a, stolen["pushed_b"], remote_main)
    assert _remote_oid(clone_a, ref) == ""


def test_lease_lost_during_a_repeated_candidate_check_prevents_the_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list item 7 (`AD-643`, `AD-716`): when the target advances during
    the candidate check and another host takes the lease during the repeated check,
    the merge does not push while that host owns the lease, and delivers after it."""
    bare, clone_a, clone_b = _make_bare_and_two_clones(tmp_path)
    _configure_origin_for_merge(bare, clone_a)
    wt_a = _add_closed_feature_worktree(
        clone_a, tmp_path / "wt-a", slug="feat-a", file_name="a.py", file_content="A = 1\n"
    )
    monkeypatch.setenv(heavy_run.DIRECTORY_VARIABLE, str(tmp_path / "heavy-a"))
    monkeypatch.delenv(heavy_run.HOLDER_VARIABLE, raising=False)
    monkeypatch.setattr(delivery_lease, "POLL_INTERVAL_SECONDS", 0.05)
    ref = delivery_lease.lease_ref("main")

    def advance_main(name: str) -> str:
        _git(clone_b, "fetch", "-q", "origin")
        _git(clone_b, "reset", "-q", "--hard", "origin/main")
        (clone_b / name).write_text("B = 1\n", encoding="utf-8")
        _git(clone_b, "add", name)
        _git(clone_b, "commit", "-qm", f"land {name}")
        _git(clone_b, "push", "-q", "origin", "main")
        return _git(clone_b, "rev-parse", "HEAD")

    advance_main("before.py")
    landed: list[str] = []
    other: list[delivery_lease.LeaseHandle] = []

    def on_verify(checkout: Path, slug: str, target: str) -> None:
        if not landed:
            landed.append(advance_main("during.py"))
        elif not other:
            deleted, _ = delivery_lease._cas_delete(
                clone_b, ref, _remote_oid(clone_b, ref)
            )
            assert deleted
            lease, _ = delivery_lease._try_acquire(clone_b, "feat-b", "main")
            assert lease is not None and lease.active
            other.append(lease)

    real_wait = delivery_lease._wait_until_free
    waits: list[str] = []

    def release_other_while_waiting(*args: Any) -> None:
        waits.append(_git(bare, "rev-parse", "main"))
        other[0].release()
        real_wait(*args)

    monkeypatch.setattr(delivery_lease, "_wait_until_free", release_other_while_waiting)
    _stub_fast_merge_checks(monkeypatch, on_verify=on_verify)

    delivered = merge.deliver(state.load(wt_a, "feat-a"))
    # The merge waited for the other host, and main had not moved at that moment.
    assert waits == landed
    assert isinstance(delivered, merge.Executed)
    assert delivered.merge_commit == _git(bare, "rev-parse", "main")
    assert merge._is_ancestor(clone_a, landed[0], delivered.merge_commit)
    assert _remote_oid(clone_a, ref) == ""


_URL = "fatal: unable to access 'https://git403.example.org/protected-403.git/': "


@pytest.mark.parametrize(
    ("command", "error", "permanent"),
    [
        ("hash-object", "error: unable to write file: No space left on device", True),
        ("push", _URL + "The requested URL returned error: 403", True),
        (
            "push",
            "error: RPC failed; HTTP 403 curl 22 The requested URL returned error: 403\n"
            "fatal: the remote end hung up unexpectedly",
            True,
        ),
        (
            "push",
            "ERROR: Permission to example/repo.git denied to reader.\n"
            "fatal: Could not read from remote repository.",
            True,
        ),
        ("push", _URL + "The requested URL returned error: 503", False),
        ("push", _URL + "Could not resolve host: git403.example.org", False),
    ],
)
def test_permanent_git_write_error_ends_admission_and_a_temporary_one_is_retried(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    error: str,
    permanent: bool,
) -> None:
    """ADLC keep-list item 7 (`AD-718`): a merge waited 4,500 s for a holder that did
    not exist after a failed local object write or a repository write denial; the
    temporary failures are the control that is retried after the same first failure."""
    _, clone, _ = _make_bare_and_two_clones(tmp_path)
    lock_dir = tmp_path / "heavy"
    monkeypatch.setenv(heavy_run.DIRECTORY_VARIABLE, str(lock_dir))
    monkeypatch.delenv(heavy_run.HOLDER_VARIABLE, raising=False)
    monkeypatch.setattr(delivery_lease, "POLL_INTERVAL_SECONDS", 0.01)
    real_git = delivery_lease._git
    attempts: list[str] = []

    def fails_once(root: Path, *args: str, **kwargs: Any) -> Any:
        if args[0] == command:
            attempts.append(command)
            if len(attempts) == 1:
                return subprocess.CompletedProcess(args, 128, b"", error.encode())
        return real_git(root, *args, **kwargs)

    monkeypatch.setattr(delivery_lease, "_git", fails_once)
    admitted: list[bool] = []

    def admit() -> None:
        with delivery_lease.held(clone, "feat", "main") as handle:
            admitted.append(handle.active)
            monkeypatch.setattr(delivery_lease, "_git", real_git)

    if permanent:
        with pytest.raises(StateError):
            admit()
        assert admitted == []
        assert attempts == [command]
    else:
        admit()
        assert admitted == [True]
        assert attempts == [command, command]
    assert not _is_flock_held(lock_dir)
    assert _tickets(lock_dir) == 0
    assert _remote_oid(clone, delivery_lease.lease_ref("main")) == ""


def test_merge_deliver_fail_open_when_origin_rejects_lease_refs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """ADLC keep-list item 7 (`AD-643`): when `origin` rejects `refs/adlc/delivery-lease/*`,
    `merge.deliver` warns and succeeds via local `heavy_run` and non-forced `push-main`."""
    bare, clone_a, _ = _make_bare_and_two_clones(tmp_path)
    _configure_origin_for_merge(bare, clone_a)
    wt_a = _add_closed_feature_worktree(
        clone_a,
        tmp_path / "wt-a",
        slug="feat-open",
        file_name="open.py",
        file_content="OPEN = True\n",
    )
    _install_reject_lease_hook(bare)
    monkeypatch.setenv(heavy_run.DIRECTORY_VARIABLE, str(tmp_path / "heavy-open"))
    monkeypatch.delenv(heavy_run.HOLDER_VARIABLE, raising=False)
    _stub_fast_merge_checks(monkeypatch)

    result = merge.deliver(state.load(wt_a, "feat-open"))
    assert isinstance(result, merge.Executed)
    assert capsys.readouterr().err != ""
    _git(clone_a, "fetch", "-q", "origin")
    assert result.merge_commit == _git(clone_a, "rev-parse", "origin/main")
    assert _remote_oid(clone_a, delivery_lease.lease_ref("main")) == ""


def test_precheck_bypass_never_creates_remote_lease_with_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list items 1 and 7 (`AD-643`) with refusal proof: attended
    proposals without `go`, active delivery holds, conflicts, and already-merged
    deliveries never push a remote lease; control proves authorized delivery does."""
    bare, clone_a, clone_b = _make_bare_and_two_clones(tmp_path)
    _configure_origin_for_merge(bare, clone_a)
    wt_a = _add_closed_feature_worktree(
        clone_a,
        tmp_path / "wt-a",
        slug="feat-gate",
        file_name="shared.py",
        file_content="V = 'feature'\n",
        stops_entry="end-only",
    )
    monkeypatch.setenv(heavy_run.DIRECTORY_VARIABLE, str(tmp_path / "heavy-gate"))
    monkeypatch.delenv(heavy_run.HOLDER_VARIABLE, raising=False)

    ref = delivery_lease.lease_ref("main")
    lease_acquired_count = {"count": 0}
    real_held = delivery_lease.held

    def spy_held(root: Path, slug: str, target_ref: str, *, budget=None):
        lease_acquired_count["count"] += 1
        return real_held(root, slug, target_ref, budget=budget)

    monkeypatch.setattr(delivery_lease, "held", spy_held)
    seen_remote_during_verify: list[str] = []
    _stub_fast_merge_checks(
        monkeypatch,
        on_verify=lambda c, s, t: seen_remote_during_verify.append(
            _remote_oid(clone_a, ref)
        ),
    )

    # 1. Attended proposal without saved `go` never touches remote lease.
    proposal = merge.deliver(state.load(wt_a, "feat-gate"))
    assert isinstance(proposal, merge.Prepared)
    assert proposal.eligible
    assert lease_acquired_count["count"] == 0
    assert _remote_oid(clone_a, ref) == ""

    # Save `go`, then attach delivery hold: still never touches remote lease.
    merge.answer(
        state.load(wt_a, "feat-gate"),
        prepared=proposal.proposal,
        answer="go",
        reason="",
        summary="Deliver feat-gate",
    )
    delivery_hold.acquire(clone_a, "feat-gate", reason="slot busy")
    held_result = merge.deliver(state.load(wt_a, "feat-gate"))
    assert isinstance(held_result, merge.Prepared)
    assert not held_result.eligible
    assert held_result.approval == "valid for this refresh"
    assert lease_acquired_count["count"] == 0
    assert _remote_oid(clone_a, ref) == ""
    delivery_hold.release(clone_a, "feat-gate")

    # 2. Conflict on `origin/main` never touches remote lease.
    wt_conflict = _add_closed_feature_worktree(
        clone_a,
        tmp_path / "wt-conflict",
        slug="feat-conflict",
        file_name="conflict.py",
        file_content="X = 'branch'\n",
    )
    _git(clone_b, "fetch", "-q", "origin")
    _git(clone_b, "reset", "--hard", "origin/main")
    (clone_b / "conflict.py").write_text("X = 'origin'\n", encoding="utf-8")
    _git(clone_b, "add", "conflict.py")
    _git(clone_b, "commit", "-qm", "conflicting main change")
    _git(clone_b, "push", "-q", "origin", "main")
    conflict_result = merge.deliver(state.load(wt_conflict, "feat-conflict"))
    assert isinstance(conflict_result, merge.Prepared)
    assert conflict_result.conflicts
    assert lease_acquired_count["count"] == 0

    # 3. Control step: authorized `feat-gate` DOES acquire remote lease and deletes it on exit.
    delivered = merge.deliver(state.load(wt_a, "feat-gate"))
    assert isinstance(delivered, merge.Executed)
    assert lease_acquired_count["count"] == 1
    assert seen_remote_during_verify and all(seen_remote_during_verify)
    assert _remote_oid(clone_a, ref) == ""

    # 4. Already-merged delivery never touches remote lease again.
    again = merge.deliver(state.load(wt_a, "feat-gate"))
    assert isinstance(again, merge.Prepared) and again.delivered
    assert lease_acquired_count["count"] == 1


def test_remote_lease_acquisition_expiry_in_merge_deliver_and_execute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADLC keep-list items 5 and 7 (`AD-643`): acquisition expiry while waiting
    on another host's remote lease leaves zero candidate commits, clean checkout,
    saved `go` intact, and the active holder's lease untouched."""
    bare, clone_a, clone_b = _make_bare_and_two_clones(tmp_path)
    _configure_origin_for_merge(bare, clone_a)
    wt_a = _add_closed_feature_worktree(
        clone_a,
        tmp_path / "wt-a",
        slug="feat-exp",
        file_name="exp.py",
        file_content="E = 1\n",
        stops_entry="end-only",
    )
    monkeypatch.setenv(heavy_run.DIRECTORY_VARIABLE, str(tmp_path / "heavy-exp"))
    monkeypatch.delenv(heavy_run.HOLDER_VARIABLE, raising=False)
    calls = _stub_fast_merge_checks(monkeypatch)

    proposal = merge.deliver(state.load(wt_a, "feat-exp"))
    assert isinstance(proposal, merge.Prepared)
    merge.answer(
        state.load(wt_a, "feat-exp"),
        prepared=proposal.proposal,
        answer="go",
        reason="",
        summary="Deliver feat-exp",
    )
    before_head = _git(wt_a, "rev-parse", "HEAD")

    # Seed an active unexpired lease held by another host.
    ref = delivery_lease.lease_ref("main")
    future = clock.utc_now() + timedelta(minutes=5)
    active_rec = delivery_lease.LeaseRecord(
        version=1,
        target="main",
        lease_id="other-host-lease",
        slug="other-feat",
        host="other-host",
        pid=8888,
        acquired_at=delivery_lease._format_utc(clock.utc_now()),
        renewed_at=delivery_lease._format_utc(clock.utc_now()),
        ttl_seconds=300.0,
        expires_at=delivery_lease._format_utc(future),
        expires_at_utc=future,
    )
    active_oid = delivery_lease._create_lease_commit(clone_b, active_rec)
    assert active_oid is not None
    outcome, _, _ = delivery_lease._cas_push(clone_b, ref, active_oid, "")
    assert outcome == "ok"

    monkeypatch.setattr(delivery_lease, "ACQUISITION_SECONDS", 0)
    monkeypatch.setattr(delivery_lease, "POLL_INTERVAL_SECONDS", 0.05)

    # 1. `merge.deliver` returns expired Prepared without mutating tree or deleting active lease.
    expired = merge.deliver(state.load(wt_a, "feat-exp"))
    assert isinstance(expired, merge.Prepared)
    assert not expired.eligible
    assert not expired.retryable
    assert expired.approval == "valid for this refresh"
    assert _git(wt_a, "rev-parse", "HEAD") == before_head
    assert _git(wt_a, "status", "--porcelain") == ""
    assert calls == []
    assert _remote_oid(clone_a, ref) == active_oid

    # 2. Standalone `merge.execute` raises StateError while preserving saved `go` and active lease.
    with pytest.raises(StateError):
        merge.execute(
            state.load(wt_a, "feat-exp"),
            source=proposal.source,
            target=proposal.target,
            open_failure="none",
            summary="Deliver feat-exp",
        )
    assert _git(wt_a, "rev-parse", "HEAD") == before_head
    assert _git(wt_a, "status", "--porcelain") == ""
    assert merge.observe(state.load(wt_a, "feat-exp")).approval == "valid for this refresh"
    assert _remote_oid(clone_a, ref) == active_oid
