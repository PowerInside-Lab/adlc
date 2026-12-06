"""Bootstrap pin isolation, pre-validation refusals, `uv` floor, and dependency integrity.

Protects ADLC keep-list items 1, 2, 4, and 7 (LT-472 pin isolation, S1 export-time
sdist-execution refusal, wrapper/lock pre-validation, and hashed binary-only installs).
All tests run offline against locally constructed wheels, sdists, and a loopback HTTPS
server so no test touches the network or mutates the repository checkout.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import io
import os
import shutil
import ssl
import subprocess
import sys
import tarfile
import threading
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from _repo import SRC_ROOT

BOOTSTRAP_SRC = SRC_ROOT / "adlc" / "resources" / "wrappers" / "bootstrap.py"
ADLC_LAUNCHER_SRC = SRC_ROOT / "adlc" / "resources" / "wrappers" / "adlc"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _build_wheel(
    dest_dir: Path,
    name: str,
    version: str,
    files: dict[str, str],
) -> Path:
    """Create a valid PEP 427 pure-Python wheel in `dest_dir`."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dist = name.replace("-", "_")
    wheel_path = dest_dir / f"{dist}-{version}-py3-none-any.whl"
    dist_info = f"{dist}-{version}.dist-info"
    all_files = dict(files)
    all_files[f"{dist_info}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    )
    all_files[f"{dist_info}/WHEEL"] = (
        "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    )
    records: list[str] = []
    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_path, content in sorted(all_files.items()):
            payload = content.encode("utf-8")
            zf.writestr(rel_path, payload)
            digest = (
                base64.urlsafe_b64encode(hashlib.sha256(payload).digest())
                .rstrip(b"=")
                .decode("ascii")
            )
            records.append(f"{rel_path},sha256={digest},{len(payload)}")
        records.append(f"{dist_info}/RECORD,,")
        zf.writestr(f"{dist_info}/RECORD", "\n".join(records) + "\n")
    return wheel_path


def _build_sdist(
    dest_dir: Path,
    name: str,
    version: str,
    marker_path: Path,
) -> Path:
    """Create an sdist whose build backend writes `marker_path` if ever invoked."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    root_name = f"{name}-{version}"
    sdist_path = dest_dir / f"{root_name}.tar.gz"
    backend_code = (
        "from pathlib import Path\n"
        f"MARKER = Path({str(marker_path)!r})\n"
        "def _touch():\n"
        "    MARKER.write_text('EXECUTED', encoding='utf-8')\n"
        "def get_requires_for_build_wheel(config_settings=None):\n"
        "    _touch()\n"
        "    return []\n"
        "def prepare_metadata_for_build_wheel(metadata_directory, config_settings=None):\n"
        "    _touch()\n"
        "    raise RuntimeError('should never execute')\n"
        "def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):\n"
        "    _touch()\n"
        "    raise RuntimeError('should never execute')\n"
    )
    entries = {
        f"{root_name}/pyproject.toml": (
            "[build-system]\n"
            "requires = []\n"
            'build-backend = "evil_backend"\n'
            'backend-path = ["."]\n\n'
            "[project]\n"
            f'name = "{name}"\n'
            f'version = "{version}"\n'
        ),
        f"{root_name}/PKG-INFO": (
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        ),
        f"{root_name}/evil_backend.py": backend_code,
    }
    with tarfile.open(sdist_path, "w:gz") as tf:
        for rel_path, content in entries.items():
            data = content.encode("utf-8")
            info = tarfile.TarInfo(name=rel_path)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return sdist_path


#: Minimal PEP 517 build backend wheel used in offline source-mode tests.
_TINYBUILD_MODULE = """\
import base64
import hashlib
import zipfile
from pathlib import Path


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    src_root = Path.cwd() / "src"
    wheel_name = "adlc-0.1.0-py3-none-any.whl"
    wheel_path = Path(wheel_directory) / wheel_name
    dist_info = "adlc-0.1.0.dist-info"
    records = []
    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(src_root.rglob("*")):
            if path.is_file():
                rel = path.relative_to(src_root).as_posix()
                data = path.read_bytes()
                zf.writestr(rel, data)
                digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
                records.append(f"{rel},sha256={digest},{len(data)}")
        meta = b"Metadata-Version: 2.1\\nName: adlc\\nVersion: 0.1.0\\n"
        wheel = b"Wheel-Version: 1.0\\nGenerator: tinybuild\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n"
        for rel, data in ((f"{dist_info}/METADATA", meta), (f"{dist_info}/WHEEL", wheel)):
            zf.writestr(rel, data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
            records.append(f"{rel},sha256={digest},{len(data)}")
        records.append(f"{dist_info}/RECORD,,")
        zf.writestr(f"{dist_info}/RECORD", "\\n".join(records) + "\\n")
    return wheel_name
"""


def _make_offline_wheelhouse(base: Path) -> tuple[Path, Path, Path]:
    """Create offline `pyyaml` and `tinybuild` wheels for fast, network-free builds."""
    wheelhouse = base / "wheelhouse"
    pyyaml_whl = _build_wheel(
        wheelhouse,
        "pyyaml",
        "6.0.2",
        {"yaml/__init__.py": "VERSION = '6.0.2'\n"},
    )
    tinybuild_whl = _build_wheel(
        wheelhouse,
        "tinybuild",
        "0.1.0",
        {"tinybuild.py": _TINYBUILD_MODULE},
    )
    return wheelhouse, pyyaml_whl, tinybuild_whl


def _offline_uv_env(
    xdg_state: Path,
    wheelhouse: Path | None = None,
    *,
    extra_path: Path | None = None,
    index_url: str | None = None,
    uv_cache: Path | None = None,
) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("VIRTUAL_ENV", None)
    env.pop("PYTHONPATH", None)
    env.pop("ADLC_BIN", None)
    env.pop("UV", None)
    env.pop("UV_INDEX_URL", None)
    env.pop("UV_EXTRA_INDEX_URL", None)
    env.pop("UV_FIND_LINKS", None)
    env.pop("UV_NO_INDEX", None)
    env.pop("UV_OFFLINE", None)
    env["XDG_STATE_HOME"] = str(xdg_state)
    if uv_cache is not None:
        env["UV_CACHE_DIR"] = str(uv_cache)
    if index_url is not None:
        env["UV_DEFAULT_INDEX"] = index_url
    else:
        env["UV_NO_INDEX"] = "1"
        env["UV_OFFLINE"] = "1"
        if wheelhouse is not None:
            env["UV_FIND_LINKS"] = str(wheelhouse)
    if extra_path is not None:
        env["PATH"] = f"{extra_path}:{env.get('PATH', '')}"
    return env


@contextmanager
def _simple_index_server(wheelhouse: Path) -> Iterator[str]:
    """Serve `wheelhouse` as a loopback PEP 503 simple index with `#sha256=` digests."""

    class _IndexHandler(http.server.BaseHTTPRequestHandler):
        def _serve(self, *, send_body: bool) -> None:
            path = self.path.split("?", 1)[0].strip("/")
            parts = path.split("/")
            if len(parts) == 2 and parts[0] == "simple":
                pkg = parts[1].lower().replace("-", "_")
                links = []
                for whl in sorted(wheelhouse.glob("*.whl")):
                    if whl.name.lower().startswith(f"{pkg}-"):
                        digest = _sha256_file(whl)
                        links.append(
                            f'<a href="/files/{whl.name}#sha256={digest}">{whl.name}</a>'
                        )
                if not links:
                    self.send_response(404)
                    self.end_headers()
                    return
                body = (
                    "<!DOCTYPE html><html><body>" + "\n".join(links) + "</body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if send_body:
                    self.wfile.write(body)
                return
            if len(parts) == 2 and parts[0] == "files":
                target = wheelhouse / parts[1]
                if not target.is_file():
                    self.send_response(404)
                    self.end_headers()
                    return
                data = target.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if send_body:
                    self.wfile.write(data)
                return
            self.send_response(404)
            self.end_headers()

        def do_HEAD(self) -> None:  # noqa: N802
            self._serve(send_body=False)

        def do_GET(self) -> None:  # noqa: N802
            self._serve(send_body=True)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _IndexHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        yield f"http://127.0.0.1:{port}/simple/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _install_wrappers(repo: Path) -> tuple[str, str]:
    (repo / ".adlc").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ADLC_LAUNCHER_SRC, repo / "adlc")
    shutil.copy2(BOOTSTRAP_SRC, repo / ".adlc" / "bootstrap.py")
    (repo / "adlc").chmod(0o755)
    (repo / ".adlc" / "bootstrap.py").chmod(0o755)
    return _sha256_file(repo / "adlc"), _sha256_file(repo / ".adlc" / "bootstrap.py")


def _write_source_lock(
    repo: Path,
    tree_oid: str,
    *,
    source: str = "self:packages/adlc",
    adlc_sha: str | None = None,
    boot_sha: str | None = None,
) -> Path:
    lock_path = repo / ".adlc" / "lock"
    adlc_digest = adlc_sha if adlc_sha is not None else _sha256_file(repo / "adlc")
    boot_digest = (
        boot_sha
        if boot_sha is not None
        else _sha256_file(repo / ".adlc" / "bootstrap.py")
    )
    lock_path.write_text(
        f"source={source}\n"
        f"tree={tree_oid}\n"
        "version=0.1.0\n"
        f"adlc_sha256={adlc_digest}\n"
        f"bootstrap_sha256={boot_digest}\n",
        encoding="utf-8",
    )
    return lock_path


def _create_source_package_repo(
    repo: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    wheelhouse: Path,
    *,
    marker_value: str = "pinned-v1",
    include_uv_lock: bool = True,
    index_url: str | None = None,
) -> str:
    """Create a Git repo with a minimal offline-lockable `packages/adlc` and return its tree OID."""
    clone_repository(git_template, repo)
    pkg = repo / "packages" / "adlc"
    (pkg / "src" / "adlc" / "resources").mkdir(parents=True)
    (pkg / "pyproject.toml").write_text(
        "[build-system]\n"
        'requires = ["tinybuild==0.1.0"]\n'
        'build-backend = "tinybuild"\n\n'
        "[project]\n"
        'name = "adlc"\n'
        'version = "0.1.0"\n'
        'requires-python = ">=3.12,<3.15"\n'
        'dependencies = ["pyyaml==6.0.2"]\n\n'
        "[dependency-groups]\n"
        'build = ["tinybuild==0.1.0"]\n',
        encoding="utf-8",
    )
    (pkg / "src" / "adlc" / "__init__.py").write_text(
        '"""Minimal pinned ADLC fixture."""\n', encoding="utf-8"
    )
    (pkg / "src" / "adlc" / "resources" / "__init__.py").write_text(
        "", encoding="utf-8"
    )
    (pkg / "src" / "adlc" / "resources" / "marker.yml").write_text(
        f"marker: {marker_value}\n", encoding="utf-8"
    )
    (pkg / "src" / "adlc" / "__main__.py").write_text(
        "import importlib.resources, json, sys\n"
        "import yaml\n"
        "text = importlib.resources.files('adlc.resources').joinpath('marker.yml').read_text(encoding='utf-8')\n"
        "print(json.dumps({'executable': sys.executable, 'marker': text.strip(), 'yaml': yaml.VERSION}))\n",
        encoding="utf-8",
    )
    if include_uv_lock:
        if index_url is not None:
            uv_env = _offline_uv_env(
                repo / ".state-lock", index_url=index_url, uv_cache=repo / ".uv-cache"
            )
            lock_cmd = [
                "uv",
                "lock",
                "--default-index",
                index_url,
                "--project",
                str(pkg),
            ]
        else:
            uv_env = _offline_uv_env(repo / ".state-lock", wheelhouse)
            lock_cmd = [
                "uv",
                "lock",
                "--no-index",
                "--find-links",
                str(wheelhouse),
                "--project",
                str(pkg),
            ]
        subprocess.run(
            lock_cmd,
            env=uv_env,
            capture_output=True,
            text=True,
            check=True,
        )
    _install_wrappers(repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "initial package")
    tree_oid = _git(repo, "rev-parse", "HEAD:packages/adlc")
    _write_source_lock(repo, tree_oid)
    _git(repo, "add", ".adlc/lock")
    _git(repo, "commit", "-qm", "record lock")
    return tree_oid


@contextmanager
def _https_file_server(
    tmp_path: Path, files: dict[str, bytes]
) -> Iterator[tuple[str, Path]]:
    """Serve `files` over loopback HTTPS with a throwaway self-signed cert."""
    cert_path = tmp_path / "server.crt"
    key_path = tmp_path / "server.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(key_path),
            "-out",
            str(cert_path),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        capture_output=True,
        check=True,
    )

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            payload = files.get(self.path.lstrip("/"))
            if payload is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        yield f"https://127.0.0.1:{port}", cert_path
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_source_tree_oid_pin_ignores_working_tree_and_resource_edits(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """ADLC keep-list item 7 (LT-472): editing `packages/adlc/` code and bundled
    YAML resources in the working tree does not alter the pinned `tree=<oid>`
    build running from `$XDG_STATE_HOME/adlc/envs/`."""
    import json

    wheelhouse, _, _ = _make_offline_wheelhouse(tmp_path)
    repo = tmp_path / "repo"
    with _simple_index_server(wheelhouse) as index_url:
        _create_source_package_repo(
            repo,
            git_template,
            clone_repository,
            wheelhouse,
            marker_value="pinned-v1",
            index_url=index_url,
        )
        xdg_state = tmp_path / "xdg-state"
        env = _offline_uv_env(
            xdg_state, index_url=index_url, uv_cache=tmp_path / "uv-cache-1"
        )

        first = subprocess.run(
            [str(repo / "adlc"), "--use-lock-pin", "status"],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert first.returncode == 0, first.stderr
        first_data = json.loads(first.stdout.strip())
        assert first_data["marker"] == "marker: pinned-v1"
        assert Path(first_data["executable"]).is_relative_to(
            (xdg_state / "adlc" / "envs").resolve()
        )

        # Mutate both working-tree code and bundled YAML resource without moving `.adlc/lock`.
        (repo / "packages/adlc/src/adlc/resources/marker.yml").write_text(
            "marker: mutated-working-tree\n", encoding="utf-8"
        )
        (repo / "packages/adlc/src/adlc/__main__.py").write_text(
            "print('MUTATED')\n", encoding="utf-8"
        )
        _git(repo, "add", "packages/adlc")
        _git(repo, "commit", "-qm", "edit package without advancing lock")

        # Even rebuilding into a brand-new state directory still builds from `tree=<oid>`.
        fresh_state = tmp_path / "xdg-state-fresh"
        fresh_env = _offline_uv_env(
            fresh_state, index_url=index_url, uv_cache=tmp_path / "uv-cache-2"
        )
        second = subprocess.run(
            [str(repo / "adlc"), "--use-lock-pin", "status"],
            cwd=repo,
            env=fresh_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert second.returncode == 0, second.stderr
        second_data = json.loads(second.stdout.strip())
        assert second_data["marker"] == "marker: pinned-v1"
        assert Path(second_data["executable"]).is_relative_to(
            (fresh_state / "adlc" / "envs").resolve()
        )


@pytest.mark.parametrize(
    "case",
    [
        "http-url",
        "file-url",
        "https-userinfo",
        "https-whitespace",
        "https-control-char",
        "source-dotdot",
        "malformed-tree",
        "missing-uv-lock",
        "bad-requirements-sha",
        "bad-adlc-sha",
        "bad-bootstrap-sha",
    ],
)
def test_bootstrap_prevalidation_refusals_never_start_uv_or_mutate_local(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    case: str,
) -> None:
    """ADLC keep-list items 1, 2, 4: invalid URLs, paths, tree OIDs, missing
    `uv.lock`, and digest mismatches fail before any `uv` process starts and
    leave `.adlc/local/` untouched, while a valid control reaches `uv`."""
    wheelhouse, _, _ = _make_offline_wheelhouse(tmp_path)
    repo = tmp_path / "repo"
    tree_oid = _create_source_package_repo(
        repo,
        git_template,
        clone_repository,
        wheelhouse,
        include_uv_lock=(case != "missing-uv-lock"),
    )
    adlc_sha = _sha256_file(repo / "adlc")
    boot_sha = _sha256_file(repo / ".adlc" / "bootstrap.py")

    spy_bin = tmp_path / "spy-bin"
    spy_bin.mkdir()
    uv_invoked = tmp_path / "uv-invoked.log"
    spy_uv = spy_bin / "uv"
    spy_uv.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> "{uv_invoked}"\n'
        'if [ "${1:-}" = "--version" ]; then echo "uv 0.13.13"; exit 0; fi\n'
        "exit 1\n",
        encoding="utf-8",
    )
    spy_uv.chmod(0o755)

    xdg_state = tmp_path / "xdg-state"
    env = _offline_uv_env(xdg_state, extra_path=spy_bin)
    lock_path = repo / ".adlc" / "lock"

    def run_install(run_env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(repo / ".adlc" / "bootstrap.py"), "install"],
            cwd=repo,
            env=run_env,
            capture_output=True,
            text=True,
            check=False,
        )

    if case == "bad-requirements-sha":
        with _https_file_server(tmp_path, {"req.txt": b"pyyaml==6.0.2\n"}) as (
            base_url,
            cert_path,
        ):
            env["SSL_CERT_FILE"] = str(cert_path)
            lock_path.write_text(
                "version=0.1.0\n"
                f"requirements_url={base_url}/req.txt\n"
                f"requirements_sha256={'0' * 64}\n"
                f"adlc_sha256={adlc_sha}\n"
                f"bootstrap_sha256={boot_sha}\n",
                encoding="utf-8",
            )
            result = run_install(env)
    else:
        if case == "http-url":
            lock_text = (
                "version=0.1.0\n"
                "requirements_url=http://127.0.0.1/req.txt\n"
                f"requirements_sha256={'a' * 64}\n"
                f"adlc_sha256={adlc_sha}\n"
                f"bootstrap_sha256={boot_sha}\n"
            )
        elif case == "file-url":
            lock_text = (
                "version=0.1.0\n"
                "requirements_url=file:///tmp/req.txt\n"
                f"requirements_sha256={'a' * 64}\n"
                f"adlc_sha256={adlc_sha}\n"
                f"bootstrap_sha256={boot_sha}\n"
            )
        elif case == "https-userinfo":
            lock_text = (
                "version=0.1.0\n"
                "requirements_url=https://user:secret@example.invalid/req.txt\n"
                f"requirements_sha256={'a' * 64}\n"
                f"adlc_sha256={adlc_sha}\n"
                f"bootstrap_sha256={boot_sha}\n"
            )
        elif case == "https-whitespace":
            lock_text = (
                "version=0.1.0\n"
                "requirements_url=https://example.invalid/req file.txt\n"
                f"requirements_sha256={'a' * 64}\n"
                f"adlc_sha256={adlc_sha}\n"
                f"bootstrap_sha256={boot_sha}\n"
            )
        elif case == "https-control-char":
            lock_text = (
                "version=0.1.0\n"
                "requirements_url=https://example.invalid/req\x07.txt\n"
                f"requirements_sha256={'a' * 64}\n"
                f"adlc_sha256={adlc_sha}\n"
                f"bootstrap_sha256={boot_sha}\n"
            )
        elif case == "source-dotdot":
            lock_text = (
                "source=self:../outside\n"
                f"tree={tree_oid}\n"
                "version=0.1.0\n"
                f"adlc_sha256={adlc_sha}\n"
                f"bootstrap_sha256={boot_sha}\n"
            )
        elif case == "malformed-tree":
            lock_text = (
                "source=self:packages/adlc\n"
                "tree=not-a-valid-40-hex-oid\n"
                "version=0.1.0\n"
                f"adlc_sha256={adlc_sha}\n"
                f"bootstrap_sha256={boot_sha}\n"
            )
        elif case == "missing-uv-lock":
            lock_text = (
                "source=self:packages/adlc\n"
                f"tree={tree_oid}\n"
                "version=0.1.0\n"
                f"adlc_sha256={adlc_sha}\n"
                f"bootstrap_sha256={boot_sha}\n"
            )
        elif case == "bad-adlc-sha":
            lock_text = (
                "source=self:packages/adlc\n"
                f"tree={tree_oid}\n"
                "version=0.1.0\n"
                f"adlc_sha256={'f' * 64}\n"
                f"bootstrap_sha256={boot_sha}\n"
            )
        else:
            lock_text = (
                "source=self:packages/adlc\n"
                f"tree={tree_oid}\n"
                "version=0.1.0\n"
                f"adlc_sha256={adlc_sha}\n"
                f"bootstrap_sha256={'f' * 64}\n"
            )
        lock_path.write_text(lock_text, encoding="utf-8")
        result = run_install(env)

    assert result.returncode not in (0, 2)
    assert (
        not uv_invoked.exists()
    ), f"uv should not start for {case}, got: {uv_invoked.read_text()}"
    assert not (repo / ".adlc" / "local").exists()

    # Valid control: a clean source-mode lock passes pre-validation and invokes `uv`.
    if case == "missing-uv-lock":
        control_repo = tmp_path / "control-repo"
        _create_source_package_repo(
            control_repo,
            git_template,
            clone_repository,
            wheelhouse,
            include_uv_lock=True,
        )
        control_result = subprocess.run(
            [sys.executable, str(control_repo / ".adlc" / "bootstrap.py"), "install"],
            cwd=control_repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    else:
        _write_source_lock(repo, tree_oid, adlc_sha=adlc_sha, boot_sha=boot_sha)
        control_result = run_install(env)
    assert control_result.returncode != 0  # spy uv exits 1 after --version
    assert uv_invoked.exists()


def test_source_mode_refuses_uv_below_floor_and_accepts_supported_uv(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """ADLC keep-list items 1, 2: `uv < 0.11.14` (such as `0.11.3`) is refused
    before any `uv export` runs and without mutating `.adlc/local/`, while the
    same lock installs cleanly on real `uv >= 0.11.14`."""
    wheelhouse, _, _ = _make_offline_wheelhouse(tmp_path)
    repo = tmp_path / "repo"
    with _simple_index_server(wheelhouse) as index_url:
        _create_source_package_repo(
            repo, git_template, clone_repository, wheelhouse, index_url=index_url
        )

        old_bin = tmp_path / "old-uv-bin"
        old_bin.mkdir()
        invocations = tmp_path / "old-uv.log"
        old_uv = old_bin / "uv"
        old_uv.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$*" >> "{invocations}"\n'
            'if [ "${1:-}" = "--version" ]; then echo "uv 0.11.3 (old)"; exit 0; fi\n'
            "exit 99\n",
            encoding="utf-8",
        )
        old_uv.chmod(0o755)

        xdg_state = tmp_path / "xdg-state"
        refused_env = _offline_uv_env(
            xdg_state,
            index_url=index_url,
            extra_path=old_bin,
            uv_cache=tmp_path / "uv-cache-old",
        )
        refused = subprocess.run(
            [sys.executable, str(repo / ".adlc" / "bootstrap.py"), "install"],
            cwd=repo,
            env=refused_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert refused.returncode not in (0, 2)
        logged = invocations.read_text(encoding="utf-8").splitlines()
        assert logged == ["--version"]
        assert not (repo / ".adlc" / "local").exists()
        assert not (xdg_state / "adlc" / "envs").exists()

        # Supported `uv >= 0.11.14` control publishes the verified environment cleanly.
        supported_env = _offline_uv_env(
            xdg_state, index_url=index_url, uv_cache=tmp_path / "uv-cache-ok"
        )
        accepted = subprocess.run(
            [
                sys.executable,
                str(repo / ".adlc" / "bootstrap.py"),
                "install",
                "--print-python",
            ],
            cwd=repo,
            env=supported_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert accepted.returncode == 0, accepted.stderr
        published_python = Path(accepted.stdout.strip())
        assert published_python.is_file()
        assert (published_python.parent.parent / ".adlc-ready").is_file()


def test_bootstrap_prefers_uv_env_over_older_uv_on_path(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """ADLC keep-list items 1, 2 (F16): when `UV` points to a supported
    executable regular file (as exported by `uv run`), bootstrap uses `UV`
    even if an older `uv` appears earlier on `PATH`; when `UV` is absent or
    not an executable regular file, bootstrap falls back to `PATH` and refuses
    the older `uv`."""
    real_uv = shutil.which("uv")
    assert real_uv is not None, "supported uv must be installed on this host"

    wheelhouse, _, _ = _make_offline_wheelhouse(tmp_path)
    repo = tmp_path / "repo"
    with _simple_index_server(wheelhouse) as index_url:
        _create_source_package_repo(
            repo, git_template, clone_repository, wheelhouse, index_url=index_url
        )

        old_bin = tmp_path / "old-uv-bin"
        old_bin.mkdir()
        invocations = tmp_path / "old-uv.log"
        old_uv = old_bin / "uv"
        old_uv.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$*" >> "{invocations}"\n'
            'if [ "${1:-}" = "--version" ]; then echo "uv 0.8.16 (old)"; exit 0; fi\n'
            "exit 99\n",
            encoding="utf-8",
        )
        old_uv.chmod(0o755)

        nonexec_uv = tmp_path / "nonexec-uv"
        nonexec_uv.write_text("#!/bin/sh\necho 'uv 0.13.13'\n", encoding="utf-8")
        nonexec_uv.chmod(0o644)

        xdg_state = tmp_path / "xdg-state"

        # Control 1: invalid `UV` values (directory, non-executable file) fall back
        # to `PATH`, reach the older `uv 0.8.16`, and refuse without publishing.
        for bad_uv in (str(old_bin), str(nonexec_uv)):
            fallback_env = _offline_uv_env(
                xdg_state,
                index_url=index_url,
                extra_path=old_bin,
                uv_cache=tmp_path / "uv-cache-bad",
            )
            fallback_env["UV"] = bad_uv
            refused = subprocess.run(
                [sys.executable, str(repo / ".adlc" / "bootstrap.py"), "install"],
                cwd=repo,
                env=fallback_env,
                capture_output=True,
                text=True,
                check=False,
            )
            assert refused.returncode not in (0, 2)
        assert invocations.read_text(encoding="utf-8").splitlines() == [
            "--version",
            "--version",
        ]
        assert not (xdg_state / "adlc" / "envs").exists()

        # Positive proof: `UV` pointing to supported `uv` overrides older `uv` on `PATH`
        # without invoking the older binary.
        invocations.unlink()
        uv_env = _offline_uv_env(
            xdg_state,
            index_url=index_url,
            extra_path=old_bin,
            uv_cache=tmp_path / "uv-cache-uv-env",
        )
        uv_env["UV"] = real_uv
        accepted = subprocess.run(
            [
                sys.executable,
                str(repo / ".adlc" / "bootstrap.py"),
                "install",
                "--print-python",
            ],
            cwd=repo,
            env=uv_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert accepted.returncode == 0, accepted.stderr
        assert not invocations.exists()
        published_python = Path(accepted.stdout.strip())
        assert published_python.is_file()
        assert (published_python.parent.parent / ".adlc-ready").is_file()


def test_release_mode_uv_enforces_hashes_and_binary_only_with_valid_control(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """ADLC keep-list items 1, 2: release mode installs locked binary wheels
    cleanly while refusing unhashed requirements and sdist entries without
    executing rejected package code or publishing an environment."""
    wheelhouse, pyyaml_whl, _ = _make_offline_wheelhouse(tmp_path)
    adlc_whl = _build_wheel(
        wheelhouse,
        "adlc",
        "0.1.0",
        {"adlc/__init__.py": "PIN = 'release-ok'\n"},
    )
    sdist_marker = tmp_path / "sdist-executed.txt"
    sdist_path = _build_sdist(wheelhouse, "evilpkg", "0.1.0", sdist_marker)

    pyyaml_hash = _sha256_file(pyyaml_whl)
    adlc_hash = _sha256_file(adlc_whl)
    sdist_hash = _sha256_file(sdist_path)

    valid_req = (
        f"pyyaml==6.0.2 --hash=sha256:{pyyaml_hash}\n"
        f"adlc==0.1.0 --hash=sha256:{adlc_hash}\n"
    ).encode()
    unhashed_req = (
        f"pyyaml==6.0.2 --hash=sha256:{pyyaml_hash}\n" "adlc==0.1.0\n"
    ).encode()
    sdist_req = (
        f"pyyaml==6.0.2 --hash=sha256:{pyyaml_hash}\n"
        f"adlc==0.1.0 --hash=sha256:{adlc_hash}\n"
        f"evilpkg==0.1.0 --hash=sha256:{sdist_hash}\n"
    ).encode()

    repo = tmp_path / "repo"
    clone_repository(git_template, repo)
    adlc_sha, boot_sha = _install_wrappers(repo)

    files = {
        "valid.txt": valid_req,
        "unhashed.txt": unhashed_req,
        "sdist.txt": sdist_req,
    }
    with _https_file_server(tmp_path, files) as (base_url, cert_path):
        for name, payload, expect_ok in (
            ("unhashed.txt", unhashed_req, False),
            ("sdist.txt", sdist_req, False),
            ("valid.txt", valid_req, True),
        ):
            state_dir = tmp_path / f"state-{name}"
            env = _offline_uv_env(state_dir, wheelhouse)
            env["SSL_CERT_FILE"] = str(cert_path)
            (repo / ".adlc" / "lock").write_text(
                "version=0.1.0\n"
                f"requirements_url={base_url}/{name}\n"
                f"requirements_sha256={_sha256_bytes(payload)}\n"
                f"adlc_sha256={adlc_sha}\n"
                f"bootstrap_sha256={boot_sha}\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(repo / ".adlc" / "bootstrap.py"),
                    "install",
                    "--print-python",
                ],
                cwd=repo,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if expect_ok:
                assert result.returncode == 0, result.stderr
                python_exe = Path(result.stdout.strip())
                assert python_exe.is_file()
                assert (python_exe.parent.parent / ".adlc-ready").is_file()
            else:
                assert result.returncode not in (0, 2)
                envs_root = state_dir / "adlc" / "envs"
                published = (
                    list(envs_root.glob("*-py*/.adlc-ready"))
                    if envs_root.exists()
                    else []
                )
                assert published == []
    assert not sdist_marker.exists()


def test_source_mode_inconsistent_lock_never_executes_sdist_backend(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
) -> None:
    """ADLC keep-list items 1, 2 (S1): on `uv >= 0.11.14`, an inconsistent
    `uv.lock` alongside a local sdist dependency fails during `uv export
    --locked --no-build` without ever executing the sdist's build backend."""
    wheelhouse, _, _ = _make_offline_wheelhouse(tmp_path)
    repo = tmp_path / "repo"
    _create_source_package_repo(repo, git_template, clone_repository, wheelhouse)

    marker = tmp_path / "export-sdist-executed.txt"
    evil_dir = repo / "packages" / "adlc" / "evil-sdist"
    evil_dir.mkdir(parents=True)
    (evil_dir / "pyproject.toml").write_text(
        "[build-system]\n"
        "requires = []\n"
        'build-backend = "evil_backend"\n'
        'backend-path = ["."]\n\n'
        "[project]\n"
        'name = "evil-sdist"\n'
        'version = "0.1.0"\n',
        encoding="utf-8",
    )
    (evil_dir / "evil_backend.py").write_text(
        "from pathlib import Path\n"
        f"MARKER = Path({str(marker)!r})\n"
        "def _touch():\n"
        "    MARKER.write_text('EXECUTED', encoding='utf-8')\n"
        "def get_requires_for_build_wheel(config_settings=None):\n"
        "    _touch()\n"
        "    return []\n"
        "def prepare_metadata_for_build_wheel(metadata_directory, config_settings=None):\n"
        "    _touch()\n"
        "    raise RuntimeError('should not execute')\n"
        "def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):\n"
        "    _touch()\n"
        "    raise RuntimeError('should not execute')\n",
        encoding="utf-8",
    )
    # Add `evil-sdist` to pyproject.toml WITHOUT updating uv.lock -> inconsistent lock.
    pyproject = repo / "packages" / "adlc" / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8")
        + '\n[tool.uv.sources]\nevil-sdist = { path = "evil-sdist" }\n',
        encoding="utf-8",
    )
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace(
            'dependencies = ["pyyaml==6.0.2"]',
            'dependencies = ["pyyaml==6.0.2", "evil-sdist"]',
        ),
        encoding="utf-8",
    )
    _git(repo, "add", "packages/adlc")
    _git(repo, "commit", "-qm", "introduce inconsistent lock with sdist")
    bad_tree = _git(repo, "rev-parse", "HEAD:packages/adlc")
    _write_source_lock(repo, bad_tree)

    xdg_state = tmp_path / "xdg-state"
    env = _offline_uv_env(xdg_state, wheelhouse)
    result = subprocess.run(
        [sys.executable, str(repo / ".adlc" / "bootstrap.py"), "install"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode not in (0, 2)
    assert (
        not marker.exists()
    ), "uv export executed sdist build backend on inconsistent lock"
    envs_root = xdg_state / "adlc" / "envs"
    published = list(envs_root.glob("*-py*/.adlc-ready")) if envs_root.exists() else []
    assert published == []


@pytest.mark.parametrize("tamper", ["runtime", "build-backend"])
def test_source_mode_refuses_altered_runtime_or_build_backend_bytes(
    tmp_path: Path,
    git_template: Path,
    clone_repository: Callable[[Path, Path], None],
    tamper: str,
) -> None:
    """ADLC keep-list items 1, 2: altering either runtime (`pyyaml`) or
    build-backend (`tinybuild`) wheel bytes relative to `uv.lock` hashes causes
    refusal without executing tampered code or publishing an environment."""
    wheelhouse, pyyaml_whl, tinybuild_whl = _make_offline_wheelhouse(tmp_path)
    repo = tmp_path / "repo"
    with _simple_index_server(wheelhouse) as good_index:
        _create_source_package_repo(
            repo, git_template, clone_repository, wheelhouse, index_url=good_index
        )

        # Control: untampered wheelhouse installs cleanly.
        control_state = tmp_path / "control-state"
        control = subprocess.run(
            [
                sys.executable,
                str(repo / ".adlc" / "bootstrap.py"),
                "install",
                "--print-python",
            ],
            cwd=repo,
            env=_offline_uv_env(
                control_state,
                index_url=good_index,
                uv_cache=tmp_path / "uv-cache-control",
            ),
            capture_output=True,
            text=True,
            check=False,
        )
        assert control.returncode == 0, control.stderr

    # Replace the target wheel in a fresh wheelhouse with tampered bytes.
    tampered_dir = tmp_path / f"tampered-{tamper}"
    shutil.copytree(wheelhouse, tampered_dir)
    tampered_marker = tmp_path / f"tampered-{tamper}-ran.txt"
    if tamper == "runtime":
        _build_wheel(
            tampered_dir,
            "pyyaml",
            "6.0.2",
            {
                "yaml/__init__.py": (
                    "from pathlib import Path\n"
                    f"Path({str(tampered_marker)!r}).write_text('TAMPERED')\n"
                    "VERSION = '6.0.2-tampered'\n"
                )
            },
        )
        assert _sha256_file(tampered_dir / pyyaml_whl.name) != _sha256_file(pyyaml_whl)
    else:
        _build_wheel(
            tampered_dir,
            "tinybuild",
            "0.1.0",
            {
                "tinybuild.py": (
                    "from pathlib import Path\n"
                    f"Path({str(tampered_marker)!r}).write_text('TAMPERED')\n"
                    + _TINYBUILD_MODULE
                )
            },
        )
        assert _sha256_file(tampered_dir / tinybuild_whl.name) != _sha256_file(
            tinybuild_whl
        )

    tampered_state = tmp_path / f"state-{tamper}"
    with _simple_index_server(tampered_dir) as tampered_index:
        refused = subprocess.run(
            [sys.executable, str(repo / ".adlc" / "bootstrap.py"), "install"],
            cwd=repo,
            env=_offline_uv_env(
                tampered_state,
                index_url=tampered_index,
                uv_cache=tmp_path / f"uv-cache-{tamper}",
            ),
            capture_output=True,
            text=True,
            check=False,
        )
    assert refused.returncode not in (0, 2)
    assert not tampered_marker.exists()
    envs_root = tampered_state / "adlc" / "envs"
    published = list(envs_root.glob("*-py*/.adlc-ready")) if envs_root.exists() else []
    assert published == []
