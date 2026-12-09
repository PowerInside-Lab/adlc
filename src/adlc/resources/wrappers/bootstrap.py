#!/usr/bin/env python3
"""Stdlib-only ADLC pin verifier, installer, and dispatcher.

Parses plain `key=value` `.adlc/lock`, verifies tracked wrapper digests before
starting any `uv` process, builds and atomically publishes pinned `pyyaml`-only
environments under `$XDG_STATE_HOME/adlc/envs/` (default `~/.local/state/adlc/envs/`),
and dispatches ADLC commands without touching tracked files or stdout.
"""

from __future__ import annotations

import contextlib
import fcntl
import glob
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

#: Minimum `uv` version whose lock validation honors `--no-build`.
MIN_UV_VERSION: tuple[int, int, int] = (0, 11, 14)

#: Preferred Python version for pinned environments, then offline local fallbacks.
PREFERRED_PYTHON = "3.13"
FALLBACK_PYTHONS: tuple[str, ...] = ("3.13", "3.12", "3.14")

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_TREE_OID_RE = re.compile(r"^[0-9a-f]{40}$")
_UV_VERSION_RE = re.compile(r"\buv\s+(\d+)\.(\d+)\.(\d+)")

_SOURCE_KEYS = frozenset(
    {"source", "tree", "version", "adlc_sha256", "bootstrap_sha256"}
)
_RELEASE_KEYS = frozenset(
    {
        "version",
        "requirements_url",
        "requirements_sha256",
        "adlc_sha256",
        "bootstrap_sha256",
    }
)


class BootstrapError(Exception):
    """A bootstrap or dispatch failure; exits 1 or 126, never 2 (hook block)."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    try:
        return sha256_bytes(path.read_bytes())
    except OSError as error:
        raise BootstrapError(f"cannot read {path}: {error}") from None


def user_state_dir(environ: dict[str, str] | None = None) -> Path:
    """Resolve user state dir: `$XDG_STATE_HOME` when non-empty, else `~/.local/state`."""
    env = os.environ if environ is None else environ
    xdg = env.get("XDG_STATE_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser().resolve()
    return (Path.home() / ".local" / "state").resolve()


def envs_dir(environ: dict[str, str] | None = None) -> Path:
    return user_state_dir(environ) / "adlc" / "envs"


def parse_lock(lock_path: Path) -> dict[str, str]:
    """Parse a plain `key=value` `.adlc/lock` file and validate its mode and keys."""
    try:
        raw = lock_path.read_text(encoding="utf-8")
    except OSError as error:
        raise BootstrapError(f"cannot read lock file {lock_path}: {error}") from None
    data: dict[str, str] = {}
    for lineno, line in enumerate(raw.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "=" not in stripped:
            raise BootstrapError(f"malformed lock line {lineno} in {lock_path}")
        key, value = stripped.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or key in data:
            raise BootstrapError(f"invalid or duplicate key {key!r} in {lock_path}")
        data[key] = value
    keys = frozenset(data)
    if keys == _SOURCE_KEYS:
        data["_mode"] = "source"
    elif keys == _RELEASE_KEYS:
        data["_mode"] = "release"
    else:
        raise BootstrapError(
            f"lock file {lock_path} has invalid key set {sorted(keys)}; "
            "expected source mode or release mode keys"
        )
    if not data["version"]:
        raise BootstrapError(f"lock file {lock_path} has empty version")
    for digest_key in ("adlc_sha256", "bootstrap_sha256"):
        if not _SHA256_RE.fullmatch(data[digest_key]):
            raise BootstrapError(
                f"lock file {lock_path} has invalid {digest_key}: {data[digest_key]!r}"
            )
    if data["_mode"] == "source":
        validate_source_spec(data["source"], data["tree"])
    else:
        validate_release_url(data["requirements_url"])
        if not _SHA256_RE.fullmatch(data["requirements_sha256"]):
            raise BootstrapError(
                f"lock file {lock_path} has invalid requirements_sha256"
            )
    return data


def validate_source_spec(source: str, tree: str) -> str:
    """Validate `source=self:<repo-relative-subpath>` and 40-hex Git tree OID."""
    if not source.startswith("self:"):
        raise BootstrapError(f"unsupported source specification: {source!r}")
    subpath = source[len("self:") :]
    if not subpath or subpath.startswith("/") or "\\" in subpath:
        raise BootstrapError(f"source subpath must be repo-relative: {source!r}")
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in subpath):
        raise BootstrapError(
            f"source subpath contains control or whitespace characters: {source!r}"
        )
    parts = subpath.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise BootstrapError(f"source subpath escapes repository root: {source!r}")
    if not _TREE_OID_RE.fullmatch(tree):
        raise BootstrapError(f"invalid Git tree OID in lock: {tree!r}")
    return subpath


def validate_release_url(url: str) -> str:
    """Allow only HTTPS URLs with no embedded userinfo, whitespace, or control chars."""
    if not url:
        raise BootstrapError("requirements_url is empty")
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in url):
        raise BootstrapError(
            "requirements_url contains whitespace or control characters"
        )
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https":
        raise BootstrapError(
            f"requirements_url must use https://, got {parsed.scheme!r}"
        )
    if not parsed.hostname:
        raise BootstrapError("requirements_url is missing a hostname")
    if (
        parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
    ):
        raise BootstrapError("requirements_url must not contain embedded credentials")
    return url


def validate_wrappers(root: Path, lock: dict[str, str]) -> None:
    """Verify tracked `adlc` and `.adlc/bootstrap.py` against lock SHA-256 digests."""
    adlc_path = root / "adlc"
    bootstrap_path = root / ".adlc" / "bootstrap.py"
    actual_adlc = sha256_file(adlc_path)
    if actual_adlc != lock["adlc_sha256"]:
        raise BootstrapError(
            f"tracked wrapper digest mismatch for {adlc_path}: "
            f"expected {lock['adlc_sha256']}, got {actual_adlc}"
        )
    actual_bootstrap = sha256_file(bootstrap_path)
    if actual_bootstrap != lock["bootstrap_sha256"]:
        raise BootstrapError(
            f"tracked wrapper digest mismatch for {bootstrap_path}: "
            f"expected {lock['bootstrap_sha256']}, got {actual_bootstrap}"
        )


def validate_adlc_bin(path_str: str) -> Path:
    """Validate an explicit `ADLC_BIN` override: existing executable regular file."""
    if not path_str or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path_str):
        raise BootstrapError(
            "ADLC_BIN is empty or contains control characters", exit_code=126
        )
    candidate = Path(path_str)
    if not (candidate.is_file() and os.access(candidate, os.X_OK)):
        raise BootstrapError(
            f"ADLC_BIN is not an executable regular file: {candidate}",
            exit_code=126,
        )
    return candidate


def pin_digest(lock: dict[str, str]) -> str:
    """Deterministic short digest identifying the pinned ADLC environment."""
    if lock["_mode"] == "source":
        payload = f"source\n{lock['source']}\n{lock['tree']}\n{lock['version']}\n"
    else:
        payload = f"release\n{lock['version']}\n{lock['requirements_sha256']}\n"
    return sha256_bytes(payload.encode("utf-8"))[:16]


def _platform_tag() -> str:
    system = platform.system().lower() or "unknown"
    machine = platform.machine().lower() or "unknown"
    return f"{system}-{machine}"


def _find_uv(environ: dict[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    uv_env = env.get("UV", "").strip()
    if uv_env:
        candidate = Path(uv_env)
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    uv_bin = shutil.which("uv", path=env.get("PATH"))
    if not uv_bin:
        raise BootstrapError("`uv` was not found on PATH; install uv >= 0.11.14")
    return uv_bin


def check_uv_version(
    uv_bin: str, environ: dict[str, str] | None = None
) -> tuple[int, int, int]:
    """Require `uv >= 0.11.14` so `uv export --locked --no-build` enforces `--no-build`."""
    try:
        result = subprocess.run(
            [uv_bin, "--version"],
            env=environ,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as error:
        raise BootstrapError(f"cannot execute {uv_bin} --version: {error}") from None
    if result.returncode != 0:
        raise BootstrapError(
            f"{uv_bin} --version exited {result.returncode}: {result.stderr.strip()}"
        )
    match = _UV_VERSION_RE.search(result.stdout)
    if not match:
        raise BootstrapError(f"cannot parse uv version from {result.stdout.strip()!r}")
    version = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    if version < MIN_UV_VERSION:
        min_text = ".".join(str(part) for part in MIN_UV_VERSION)
        got_text = ".".join(str(part) for part in version)
        raise BootstrapError(
            f"uv {got_text} is unsupported for source-mode lock exports; "
            f"upgrade to uv >= {min_text} (older uv ignores --no-build during lock validation)"
        )
    return version


def _run_uv(
    argv: list[str], *, cwd: Path | None = None, environ: dict[str, str] | None = None
) -> None:
    """Run `uv` sending both stdout and stderr to `sys.stderr`."""
    try:
        result = subprocess.run(
            argv,
            cwd=cwd,
            env=environ,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as error:
        raise BootstrapError(f"failed to run {argv[0]}: {error}") from None
    if result.stdout:
        sys.stderr.write(result.stdout)
    if result.stderr:
        sys.stderr.write(result.stderr)
    if result.returncode != 0:
        raise BootstrapError(
            f"command failed (exit {result.returncode}): {' '.join(argv)}"
        )


def _create_venv(
    uv_bin: str, destination: Path, *, environ: dict[str, str] | None = None
) -> tuple[int, int]:
    """Create a venv preferring Python 3.13, falling back offline to local CPython 3.12-3.14."""
    attempts: list[list[str]] = [
        [uv_bin, "venv", "--quiet", "--python", PREFERRED_PYTHON, str(destination)],
        *[
            [
                uv_bin,
                "venv",
                "--quiet",
                "--no-python-downloads",
                "--python",
                ver,
                str(destination),
            ]
            for ver in FALLBACK_PYTHONS
        ],
    ]
    last_error = ""
    for command in attempts:
        if destination.exists():
            shutil.rmtree(destination, ignore_errors=True)
        try:
            result = subprocess.run(
                command,
                env=environ,
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as error:
            raise BootstrapError(f"failed to run {uv_bin}: {error}") from None
        if result.returncode == 0:
            python_exe = destination / "bin" / "python"
            ver_out = subprocess.run(
                [
                    str(python_exe),
                    "-c",
                    "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if ver_out.returncode == 0:
                parts = ver_out.stdout.strip().split(".")
                if len(parts) == 2:
                    major, minor = int(parts[0]), int(parts[1])
                    if (major, minor) >= (3, 12) and (major, minor) < (3, 15):
                        return major, minor
        last_error = (result.stderr or result.stdout).strip()
    raise BootstrapError(
        f"could not create Python 3.12-3.14 virtual environment: {last_error}"
    )


def _safe_extract_tar(archive_bytes: bytes, destination: Path) -> None:
    destination_resolved = destination.resolve()
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:") as tf:
        if hasattr(tarfile, "data_filter"):
            tf.extractall(destination, filter="data")
            return
        for member in tf.getmembers():
            if member.issym() or member.islnk() or member.isdev():
                raise BootstrapError(f"refusing special archive entry: {member.name!r}")
            target = (destination / member.name).resolve()
            try:
                target.relative_to(destination_resolved)
            except ValueError:
                raise BootstrapError(
                    f"archive member escapes destination: {member.name!r}"
                ) from None
        tf.extractall(destination)


def _extract_source_tree(root: Path, tree: str, destination: Path) -> None:
    """Extract `git archive --format=tar <tree>` into `destination` without a shell."""
    try:
        result = subprocess.run(
            ["git", "archive", "--format=tar", tree],
            cwd=root,
            capture_output=True,
            check=False,
        )
    except OSError as error:
        raise BootstrapError(f"failed to run git archive: {error}") from None
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise BootstrapError(f"git archive {tree} failed: {detail}")
    destination.mkdir(parents=True, exist_ok=True)
    _safe_extract_tar(result.stdout, destination)


def _download_release_requirements(url: str, expected_sha256: str) -> bytes:
    """Fetch HTTPS requirements file and verify its SHA-256 before invoking `uv`."""
    validate_release_url(url)
    try:
        with urllib.request.urlopen(url, timeout=30) as response:  # noqa: S310
            data = response.read()
    except (OSError, urllib.error.URLError) as error:
        raise BootstrapError(f"failed to download {url}: {error}") from None
    actual = sha256_bytes(data)
    if actual != expected_sha256:
        raise BootstrapError(
            f"requirements_sha256 mismatch for {url}: expected {expected_sha256}, got {actual}"
        )
    return data


@contextlib.contextmanager
def _cache_lock(lock_file: Path):
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    with lock_file.open("a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _find_cached_env(base: Path, digest: str, plat: str) -> Path | None:
    """Return an existing verified cached environment matching `digest` and `plat`."""
    for ver in FALLBACK_PYTHONS:
        candidate = base / f"{digest}-py{ver}-{plat}"
        if (candidate / "bin" / "python").is_file() and (
            candidate / ".adlc-ready"
        ).is_file():
            return candidate
    return None


def _rewrite_staging_shebangs(staging_env: Path, final_env: Path) -> None:
    """Rewrite console-script `#!` shebangs from `staging_env` to `final_env` before atomic publish."""
    bin_dir = staging_env / "bin"
    if not bin_dir.is_dir():
        return
    old_prefix = f"#!{staging_env}".encode()
    new_prefix = f"#!{final_env}".encode()
    for entry in bin_dir.iterdir():
        if entry.is_symlink() or not entry.is_file():
            continue
        try:
            raw = entry.read_bytes()
        except OSError:
            continue
        if raw.startswith(old_prefix):
            first_nl = raw.find(b"\n")
            if first_nl == -1:
                updated = new_prefix + raw[len(old_prefix) :]
            else:
                updated = new_prefix + raw[len(old_prefix) : first_nl] + raw[first_nl:]
            entry.write_bytes(updated)


def _verify_env(env_dir: Path) -> None:
    python_exe = env_dir / "bin" / "python"
    result = subprocess.run(
        [str(python_exe), "-c", "import adlc, yaml"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise BootstrapError(
            f"installed ADLC environment failed verification: {result.stderr.strip()}"
        )


def ensure_env(
    root: Path,
    lock: dict[str, str],
    *,
    environ: dict[str, str] | None = None,
    validate_checkout_wrappers: bool = True,
) -> Path:
    """Ensure the pinned environment for `lock` exists in user state and return its dir."""
    env = dict(os.environ if environ is None else environ)
    env.pop("VIRTUAL_ENV", None)
    env.pop("PYTHONPATH", None)
    if validate_checkout_wrappers:
        validate_wrappers(root, lock)

    digest = pin_digest(lock)
    plat = _platform_tag()
    base = envs_dir(env)

    # Pre-validate release/source inputs BEFORE creating dirs, locking, or spawning `uv`.
    downloaded_requirements: bytes | None = None
    tmp_dir_obj: tempfile.TemporaryDirectory[str] | None = None
    src_dir: Path | None = None

    try:
        if lock["_mode"] == "release":
            validate_release_url(lock["requirements_url"])
        else:
            validate_source_spec(lock["source"], lock["tree"])

        # Fast path: reuse already-published verified environment.
        cached = _find_cached_env(base, digest, plat)
        if cached is not None:
            return cached

        if lock["_mode"] == "release":
            downloaded_requirements = _download_release_requirements(
                lock["requirements_url"], lock["requirements_sha256"]
            )
            uv_bin = _find_uv(env)
        else:
            tmp_dir_obj = tempfile.TemporaryDirectory(prefix="adlc-src-")
            tmp_root = Path(tmp_dir_obj.name)
            src_dir = tmp_root / "src"
            _extract_source_tree(root, lock["tree"], src_dir)
            if not (src_dir / "uv.lock").is_file():
                raise BootstrapError(
                    f"source archive {lock['tree']} is missing required uv.lock"
                )
            uv_bin = _find_uv(env)
            check_uv_version(uv_bin, environ=env)

        base.mkdir(parents=True, exist_ok=True)
        lock_file = base / ".locks" / f"{digest}-{plat}.lock"
        with _cache_lock(lock_file):
            cached = _find_cached_env(base, digest, plat)
            if cached is not None:
                return cached

            staging_env = Path(tempfile.mkdtemp(prefix=f".{digest}.staging-", dir=base))
            try:
                if lock["_mode"] == "release":
                    assert downloaded_requirements is not None
                    major, minor = _create_venv(uv_bin, staging_env, environ=env)
                    with tempfile.TemporaryDirectory(prefix="adlc-rel-") as rel_tmp:
                        req_file = Path(rel_tmp) / "requirements.txt"
                        req_file.write_bytes(downloaded_requirements)
                        _run_uv(
                            [
                                uv_bin,
                                "pip",
                                "sync",
                                "--quiet",
                                "--python",
                                str(staging_env / "bin" / "python"),
                                "--require-hashes",
                                "--only-binary",
                                ":all:",
                                str(req_file),
                            ],
                            environ=env,
                        )
                else:
                    assert tmp_dir_obj is not None and src_dir is not None
                    tmp_root = Path(tmp_dir_obj.name)
                    runtime_req = tmp_root / "runtime-requirements.txt"
                    build_req = tmp_root / "build-requirements.txt"
                    build_venv = tmp_root / "build-venv"
                    dist_dir = tmp_root / "dist"

                    _run_uv(
                        [
                            uv_bin,
                            "export",
                            "--quiet",
                            "--project",
                            str(src_dir),
                            "--locked",
                            "--no-build",
                            "--format",
                            "requirements.txt",
                            "--no-dev",
                            "--no-default-groups",
                            "--no-emit-project",
                            "--output-file",
                            str(runtime_req),
                        ],
                        environ=env,
                    )
                    _run_uv(
                        [
                            uv_bin,
                            "export",
                            "--quiet",
                            "--project",
                            str(src_dir),
                            "--locked",
                            "--no-build",
                            "--format",
                            "requirements.txt",
                            "--only-group",
                            "build",
                            "--no-emit-project",
                            "--output-file",
                            str(build_req),
                        ],
                        environ=env,
                    )
                    major, minor = _create_venv(uv_bin, staging_env, environ=env)
                    _create_venv(uv_bin, build_venv, environ=env)
                    _run_uv(
                        [
                            uv_bin,
                            "pip",
                            "sync",
                            "--quiet",
                            "--python",
                            str(staging_env / "bin" / "python"),
                            "--require-hashes",
                            "--only-binary",
                            ":all:",
                            str(runtime_req),
                        ],
                        environ=env,
                    )
                    _run_uv(
                        [
                            uv_bin,
                            "pip",
                            "sync",
                            "--quiet",
                            "--python",
                            str(build_venv / "bin" / "python"),
                            "--require-hashes",
                            "--only-binary",
                            ":all:",
                            str(build_req),
                        ],
                        environ=env,
                    )
                    _run_uv(
                        [
                            uv_bin,
                            "build",
                            "--quiet",
                            "--wheel",
                            "--no-build-isolation",
                            "--python",
                            str(build_venv / "bin" / "python"),
                            "--out-dir",
                            str(dist_dir),
                            str(src_dir),
                        ],
                        environ=env,
                    )
                    wheels = sorted(glob.glob(str(dist_dir / "adlc-*.whl")))
                    if len(wheels) != 1:
                        raise BootstrapError(
                            f"expected exactly 1 built adlc wheel, found {wheels}"
                        )
                    _run_uv(
                        [
                            uv_bin,
                            "pip",
                            "install",
                            "--quiet",
                            "--python",
                            str(staging_env / "bin" / "python"),
                            "--no-deps",
                            wheels[0],
                        ],
                        environ=env,
                    )

                _verify_env(staging_env)
                final_env = base / f"{digest}-py{major}.{minor}-{plat}"
                _rewrite_staging_shebangs(staging_env, final_env)
                (staging_env / ".adlc-ready").write_text(
                    f"{digest}\n", encoding="utf-8"
                )
                if final_env.exists():
                    shutil.rmtree(staging_env, ignore_errors=True)
                    return final_env
                os.replace(staging_env, final_env)
                return final_env
            except BaseException:
                shutil.rmtree(staging_env, ignore_errors=True)
                raise
    finally:
        if tmp_dir_obj is not None:
            tmp_dir_obj.cleanup()


def _read_local_state(root: Path) -> dict[str, Any]:
    state_path = root / ".adlc" / "local" / "state.json"
    if not state_path.is_file():
        return {}
    try:
        parsed = json.loads(state_path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else {}
    except (OSError, ValueError):
        return {}


def _resolve_active_env(root: Path, state_data: dict[str, Any]) -> Path | None:
    active_pin = state_data.get("active_pin")
    if not isinstance(active_pin, str) or not active_pin.strip():
        return None
    candidate = envs_dir() / active_pin.strip()
    if (candidate / "bin" / "python").is_file() and (
        candidate / ".adlc-ready"
    ).is_file():
        return candidate
    return None


def _exec_python(env_dir: Path, root: Path, args: list[str], *, use_lock_pin: bool = False) -> int:
    python_exe = str(env_dir / "bin" / "python")
    child_env = dict(os.environ)
    child_env["ADLC_CHECKOUT_ROOT"] = str(root.resolve())
    if use_lock_pin:
        child_env["_ADLC_LOCK_PIN"] = hashlib.sha256((root / ".adlc/lock").read_bytes()).hexdigest()
    # `-E` ignores ambient `PYTHONPATH` on ADLC's `sys.path` while preserving it in
    # `os.environ` so `./adlc heavy-run -- <cmd>` forwards the caller's `PYTHONPATH`.
    os.execve(python_exe, [python_exe, "-E", "-m", "adlc", *args], child_env)
    return 0


def _exec_bin(executable: Path, root: Path, args: list[str]) -> int:
    child_env = dict(os.environ)
    child_env["ADLC_CHECKOUT_ROOT"] = str(root.resolve())
    os.execve(str(executable), [str(executable), *args], child_env)
    return 0


def _cmd_install(argv: list[str]) -> int:
    root = Path(__file__).resolve().parent.parent
    lock_path: Path | None = None
    print_python = False
    print_env_name = False
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--root" and idx + 1 < len(argv):
            root = Path(argv[idx + 1]).resolve()
            idx += 2
        elif arg == "--lock" and idx + 1 < len(argv):
            lock_path = Path(argv[idx + 1]).resolve()
            idx += 2
        elif arg == "--print-python":
            print_python = True
            idx += 1
        elif arg == "--print-env-name":
            print_env_name = True
            idx += 1
        else:
            raise BootstrapError(f"unknown install argument: {arg!r}")
    target_lock = lock_path or (root / ".adlc" / "lock")
    lock = parse_lock(target_lock)
    env_dir = ensure_env(root, lock, validate_checkout_wrappers=True)
    if print_python:
        sys.stdout.write(str(env_dir / "bin" / "python") + "\n")
    elif print_env_name:
        sys.stdout.write(env_dir.name + "\n")
    return 0


def _cmd_run(argv: list[str]) -> int:
    root = Path(__file__).resolve().parent.parent
    use_lock_pin = False
    idx = 0
    while idx < len(argv):
        arg = argv[idx]
        if arg == "--use-lock-pin":
            use_lock_pin = True
            idx += 1
        elif arg == "--root" and idx + 1 < len(argv):
            root = Path(argv[idx + 1]).resolve()
            idx += 2
        elif arg == "--":
            idx += 1
            break
        else:
            break
    adlc_args = argv[idx:]

    lock = parse_lock(root / ".adlc" / "lock")
    validate_wrappers(root, lock)

    if use_lock_pin:
        env_dir = ensure_env(root, lock, validate_checkout_wrappers=False)
        return _exec_python(env_dir, root, adlc_args, use_lock_pin=True)

    # Check explicit ADLC_BIN environment override first.
    env_adlc_bin = os.environ.get("ADLC_BIN", "").strip()
    if env_adlc_bin:
        return _exec_bin(validate_adlc_bin(env_adlc_bin), root, adlc_args)

    is_lock_target = adlc_args[:1] in (["sync"], ["install"])
    if not is_lock_target:
        state_data = _read_local_state(root)
        leased_bin = state_data.get("adlc_bin")
        if (
            isinstance(leased_bin, str)
            and leased_bin.strip()
            and state_data.get("active_pin")
        ):
            return _exec_bin(validate_adlc_bin(leased_bin.strip()), root, adlc_args)

        leased_env = _resolve_active_env(root, state_data)
        if leased_env is not None:
            return _exec_python(leased_env, root, adlc_args)

    env_dir = ensure_env(root, lock, validate_checkout_wrappers=False)
    local_bin = root / ".adlc" / "local" / "bin" / "adlc"
    local_share = root / ".adlc" / "local" / "share" / "adlc"
    needs_sync = not (local_bin.is_file() and local_share.is_dir())
    if not needs_sync and local_bin.is_file():
        try:
            needs_sync = str(env_dir / "bin" / "python") not in local_bin.read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            needs_sync = True
    if needs_sync and adlc_args[:1] not in (
        ["sync"],
        ["init"],
        ["install"],
    ):
        sync_env = dict(os.environ)
        sync_env["ADLC_CHECKOUT_ROOT"] = str(root.resolve())
        # The selected pin must enter sync before this checkout has a launcher.
        sync_env["_ADLC_LOCK_PIN"] = sha256_file(root / ".adlc/lock")
        sync_result = subprocess.run(
            [str(env_dir / "bin" / "python"), "-E", "-m", "adlc", "sync"],
            cwd=root,
            env=sync_env,
            capture_output=True,
            text=True,
            check=False,
        )
        if sync_result.stdout:
            sys.stderr.write(sync_result.stdout)
        if sync_result.stderr:
            sys.stderr.write(sync_result.stderr)
        if sync_result.returncode:
            raise BootstrapError("runtime synchronization failed; command not started", exit_code=sync_result.returncode)
        active_env = _resolve_active_env(root, _read_local_state(root))
        if active_env is not None:
            return _exec_python(active_env, root, adlc_args)
    return _exec_python(env_dir, root, adlc_args, use_lock_pin=is_lock_target)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if not args:
            raise BootstrapError("usage: bootstrap.py <install|run> ...")
        command = args[0]
        if command == "install":
            return _cmd_install(args[1:])
        if command == "run":
            return _cmd_run(args[1:])
        raise BootstrapError(f"unknown bootstrap command: {command!r}")
    except BootstrapError as error:
        sys.stderr.write(f"adlc bootstrap: {error}\n")
        return error.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
