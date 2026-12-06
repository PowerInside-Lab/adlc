"""The package and repository roots, located once for the ADLC test suite.

`PACKAGE_ROOT` and `SRC_ROOT` resolve directly from this test directory so the
suite runs identically whether embedded under `packages/adlc/` or standalone at
the repository root (and even inside an exported snapshot directory with no
`.git` directory).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = PACKAGE_ROOT / "src"


def repository_root(start: Path | None = None) -> Path:
    """The working tree's root: the nearest ancestor that holds `.git`,
    falling back to `PACKAGE_ROOT` when no `.git` marker exists.

    A worktree checkout stores `.git` as a file rather than a directory, so the
    test is existence, not `is_dir`.
    """
    origin = (start or Path(__file__)).resolve()
    for candidate in (origin, *origin.parents):
        if (candidate / ".git").exists():
            return candidate
    return PACKAGE_ROOT


REPO_ROOT = repository_root()


def write_fixture_test_map(
    root: Path,
    *,
    smoke: dict[str, list[str]] | None = None,
    source_audits: dict[str, list[str]] | None = None,
    batch_features: int | None = None,
    evening_hour: int | None = None,
    overrides: dict[str, Any] | None = None,
    config_overrides: dict[str, Any] | None = None,
) -> None:
    """Write a self-contained `.adlc/test-map.yml` (and optional `.adlc/config.yml`)
    for a synthetic test repository without reading host repository config."""
    adlc_dir = root / ".adlc"
    adlc_dir.mkdir(parents=True, exist_ok=True)
    test_map: dict[str, Any] = {
        "version": 1,
        "source_trees": ["backend", "worker", "tools"],
        "test_trees": [
            "backend/tests/",
            "tools/cli_tests/",
            "tools/persona_harness_tests/",
        ],
        "integration_tree": "backend/tests/integration/",
        "excluded_test_trees": [
            "backend/tests/acceptance/",
            "tools/aws_emulator_tests/",
        ],
        "reach_source_trees": ["backend", "worker", "tools"],
        "schema_trees": {
            "migrations": "backend/alembic/versions/",
            "models": "backend/db/models/",
            "repositories": "backend/db/repositories/",
            "migration_check": "backend/tests/integration/test_platform_harness.py",
        },
        "adlc_test_suite": "packages/adlc/tests/",
        "adlc_code_trees": ["packages/adlc/", ".agents/skills/adlc/", ".adlc/"],
        "adlc_record_trees": ["docs/features/", "docs/decisions/"],
        "adlc_code_files": [
            "AGENTS.md",
            "CLAUDE.md",
            "adlc",
            "docs/features/README.md",
            "docs/decisions/README.md",
        ],
        "always_full": [
            "requirements.txt",
            "requirements-dev.txt",
            "conftest.py",
            "backend/pyproject.toml",
            "packages/adlc/src/adlc/resources/pytest_plugin/adlc_pytest_plugin.py",
            "packages/adlc/src/adlc/resources/pytest_plugin/_adlc_pth_boot.py",
            "src/adlc/resources/pytest_plugin/adlc_pytest_plugin.py",
            "src/adlc/resources/pytest_plugin/_adlc_pth_boot.py",
        ],
        "safe_trees": [
            ".adlc/",
            ".agents/",
            ".claude/",
            "docs/",
            "frontend/",
            "packages/adlc/",
            "tools/",
        ],
        "safe_root_files": [
            "AGENTS.md",
            "CLAUDE.md",
            "README.md",
            "adlc",
            "pyrightconfig.json",
            "ruff.toml",
        ],
        "declared_reader_files": [
            ".dockerignore",
            ".gitignore",
            "terraform/global-llm-set.sh",
            "terraform/staging_deploy-terraform.sh",
            "terraform/modules/cdn/main.tf",
            "terraform/tests/cdn.tftest.hcl",
        ],
        "reverse_map": {
            ".dockerignore": [
                "backend/tests/test_docker_build_context.py",
                "backend/tests/integration/test_docker_build_context.py",
            ],
            ".gitignore": [
                "backend/tests/test_dev_database_reset.py",
                "backend/tests/test_docker_build_context.py",
                "backend/tests/integration/test_docker_build_context.py",
            ],
            "backend/tests/acceptance/": [
                "backend/tests/test_acceptance_support.py",
            ],
            "docs/": [],
            "docs/archive_docs/": [],
            "docs/scenario-catalog.md": ["tools/cli_tests/test_catalog_docs.py"],
            "docs/features/archive/demo-eval/evaluation/cases.json": [
                "tools/persona_harness_tests/test_judge.py",
            ],
            "frontend/src/api/schema.d.ts": [],
            "frontend/src/test/openapi.json": [],
            "frontend/vite.config.ts": [],
            "frontend/index.html": [],
            "frontend/public/favicon.svg": [],
            "frontend/src/App.vue": [],
            "frontend/pnpm-lock.yaml": [
                "backend/tests/test_frontend_contract_generation.py",
            ],
            "frontend/.prettierrc.json": [
                "backend/tests/test_frontend_contract_generation.py",
            ],
            "tools/cli/README.md": [
                "backend/tests/test_dev_database_reset.py",
                "tools/cli_tests/test_catalog_docs.py",
            ],
            "Makefile": ["backend/tests/test_dev_database_reset.py"],
            "scripts/db-reset.sh": [],
            "terraform/deploy.sh": ["backend/tests/test_terraform_deployment.py"],
            "terraform/global-llm-set.sh": [
                "backend/tests/test_terraform_deployment.py",
            ],
            "terraform/staging_deploy-terraform.sh": [
                "backend/tests/test_terraform_deployment.py",
            ],
            "terraform/modules/cdn/main.tf": [],
            "terraform/tests/cdn.tftest.hcl": [],
        },
        "mention_only_root_file_references": [
            ["tools/persona_harness/report.py", "docs/features/"],
        ],
        "static_check_files": [
            "Makefile",
            "ruff.toml",
            "pyrightconfig.json",
            "version.txt",
            "frontend/",
        ],
        "static_check_python_trees": ["backend/", "worker/", "tools/", "scripts/"],
        "smoke": {"adlc": [], "application": [], "frontend": []},
        "source_audits": {"adlc": [], "all": []},
    }
    if smoke is not None:
        test_map["smoke"] = {
            "adlc": list(smoke.get("adlc", [])),
            "application": list(smoke.get("application", [])),
            "frontend": list(smoke.get("frontend", [])),
        }
    if source_audits is not None:
        test_map["source_audits"] = {
            "adlc": list(source_audits.get("adlc", [])),
            "all": list(source_audits.get("all", [])),
        }
    if overrides:
        test_map.update(overrides)
    (adlc_dir / "test-map.yml").write_text(
        yaml.safe_dump(test_map, sort_keys=False), encoding="utf-8"
    )
    if (
        batch_features is not None
        or evening_hour is not None
        or config_overrides is not None
    ):
        cfg_path = adlc_dir / "config.yml"
        if cfg_path.is_file():
            cfg: dict[str, Any] = (
                yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
            )
        else:
            cfg = {"version": 1}
        cfg.setdefault("version", 1)
        if batch_features is not None or evening_hour is not None:
            reg = dict(cfg.get("regression") or {})
            if batch_features is not None:
                reg["batch_features"] = batch_features
            if evening_hour is not None:
                reg["evening_hour"] = evening_hour
            cfg["regression"] = reg
        if config_overrides:
            cfg.update(config_overrides)
        cfg_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
