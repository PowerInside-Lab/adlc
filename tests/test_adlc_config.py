"""Tests for `.adlc/config.yml` and `.adlc/test-map.yml` loading and validation.

Protects ADLC keep-list item 2: malformed configuration or path-traversal
directives refuse before any lifecycle write can target the wrong directory.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from adlc import config
from adlc.state import StateError


def test_config_and_test_map_refuse_malformed_and_path_traversal(
    tmp_path: Path,
) -> None:
    """Keep-list item 2: malformed YAML, wrong version, and path traversal refuse
    with StateError and create no files; control valid files load cleanly."""
    adlc_dir = tmp_path / ".adlc"
    adlc_dir.mkdir()

    # Control: absent files resolve default workspace paths without writing files.
    default_cfg = config.load_config(tmp_path)
    assert default_cfg.paths.features_dir == Path("docs/features")

    config_file = adlc_dir / "config.yml"
    test_map_file = adlc_dir / "test-map.yml"

    # Malformed YAML refuses.
    config_file.write_text("version: [unterminated\n", encoding="utf-8")
    with pytest.raises(StateError):
        config.load_config(tmp_path)

    # Wrong version refuses.
    config_file.write_text("version: 2\n", encoding="utf-8")
    with pytest.raises(StateError):
        config.load_config(tmp_path)

    # Path traversal in features_dir refuses and writes nothing.
    before_entries = sorted(p.name for p in tmp_path.iterdir())
    for bad_path in ("../outside", "/etc/passwd", "docs/../../escape"):
        config_file.write_text(
            f"version: 1\npaths:\n  features_dir: {bad_path}\n",
            encoding="utf-8",
        )
        with pytest.raises(StateError):
            config.load_config(tmp_path)

    assert sorted(p.name for p in tmp_path.iterdir()) == before_entries

    # Malformed test-map.yml and path traversal refuse.
    test_map_file.write_text("version: 1\nsource_trees:\n  - ../outside/\n", encoding="utf-8")
    with pytest.raises(StateError):
        config.load_test_map(tmp_path)

    test_map_file.write_text("version: 99\n", encoding="utf-8")
    with pytest.raises(StateError):
        config.load_test_map(tmp_path)

    # Control: valid config.yml and test-map.yml load cleanly with the exact same root.
    config_file.write_text(
        "version: 1\n"
        "paths:\n"
        "  features_dir: work/features\n"
        "  decisions_dir: work/decisions\n"
        "  specifications:\n"
        "    - product-spec.md\n"
        "linear:\n"
        "  team: ENG\n"
        "  project_id: proj-default\n"
        "  areas: [Core, ADLC]\n"
        "  kinds: [Bug, Feature]\n"
        "  flaky_labels: [Tests, Bug]\n"
        "spending:\n"
        "  stop_file: .local/spend-stop.json\n"
        "browser: true\n",
        encoding="utf-8",
    )
    loaded = config.load_config(tmp_path)
    assert loaded.paths.features_dir == Path("work/features")
    assert loaded.paths.decisions_dir == Path("work/decisions")
    assert loaded.paths.specifications == ("product-spec.md",)
    assert loaded.linear.accepts_project("proj-default")
    assert not loaded.linear.accepts_project("another-project")
    assert loaded.spending is not None
    assert loaded.spending.stop_file == Path(".local/spend-stop.json")
    assert loaded.browser is True

    test_map_file.write_text(
        "version: 1\n"
        "source_trees:\n"
        "  - src/\n"
        "test_trees:\n"
        "  - tests/\n"
        "reverse_map:\n"
        "  src/app.py:\n"
        "    - tests/test_app.py\n",
        encoding="utf-8",
    )
    loaded_map = config.load_test_map(tmp_path)
    assert loaded_map.source_trees == ("src/",)
    assert loaded_map.test_trees == ("tests/",)
    assert loaded_map.reverse_map == {"src/app.py": config.ReverseMapEntry(("tests/test_app.py",))}


def test_a_retired_key_is_read_from_an_earlier_commit_and_refused_by_validate(
    tmp_path: Path,
) -> None:
    """ADLC keep-list item 7 (a product feature, 2026-12-07): every parse
    refused a non-empty `smoke.frontend`, and the merge verification parses the
    test map of the commit the feature started from, which kept it, so no
    feature started before the release could merge."""
    (tmp_path / ".adlc").mkdir()
    (tmp_path / ".adlc" / "test-map.yml").write_text(
        "version: 1\nsmoke:\n  application: []\n  frontend:\n  - web/app.test.ts\n",
        encoding="utf-8",
    )
    (tmp_path / ".adlc" / "config.yml").write_text(
        "version: 1\nchecks:\n  pytest:\n    unit:\n      paths: [tests/]\n",
        encoding="utf-8",
    )
    assert config.load_test_map(tmp_path).smoke == {"application": ()}
    assert "unit" in config.load_config(tmp_path).pytest_suites
    found = config.retired_keys(tmp_path)
    assert [problem.split(":")[0] for problem in found] == [
        ".adlc/config.yml",
        ".adlc/test-map.yml",
    ]
    assert "`checks.pytest.unit.paths`" in found[0]
    assert "`smoke.frontend`" in found[1]


def test_check_invalidate_on_refuses_malformed_paths(tmp_path: Path) -> None:
    """ADLC keep-list item 1 (AD-676): malformed `checks.commands[].invalidate_on`
    paths refuse before a non-matching entry can let a stale pass carry."""
    adlc_dir = tmp_path / ".adlc"
    adlc_dir.mkdir()
    config_file = adlc_dir / "config.yml"
    before_entries = sorted(p.name for p in tmp_path.iterdir())

    bad_values = (
        '"backend/"',
        "123",
        "[/etc/passwd]",
        "[../outside/]",
        '[backend\\api.py]',
        "[C:backend/api.py]",
        '[" backend/"]',
        "[.]",
        "[123]",
    )
    for bad in bad_values:
        config_file.write_text(
            "version: 1\n"
            "checks:\n"
            "  commands:\n"
            "    - name: browser\n"
            "      command: [echo, ok]\n"
            "      paths: [web/]\n"
            f"      invalidate_on: {bad}\n",
            encoding="utf-8",
        )
        with pytest.raises(StateError):
            config.load_config(tmp_path)

    assert sorted(p.name for p in tmp_path.iterdir()) == before_entries

    # Control: valid repo-relative file and directory paths load cleanly on the same root.
    config_file.write_text(
        "version: 1\n"
        "checks:\n"
        "  commands:\n"
        "    - name: browser\n"
        "      command: [echo, ok]\n"
        "      paths: [web/]\n"
        "      exclude_paths: [web/generated/]\n"
        "      invalidate_on: [backend/, .python-version, web/generated/runtime.json]\n",
        encoding="utf-8",
    )
    assert config.load_config(tmp_path).checks[0].invalidate_on == (
        "backend/",
        ".python-version",
        "web/generated/runtime.json",
    )


def test_check_exclude_paths_refuses_invalid_and_escaping_patterns(
    tmp_path: Path,
) -> None:
    """ADLC keep-list items 1, 2, 6, 7 (AD-689): malformed or repository-escaping
    `checks.commands[].exclude_paths` entries refuse with StateError before
    verification runs and write no files; valid patterns load on the same root."""
    adlc_dir = tmp_path / ".adlc"
    adlc_dir.mkdir()
    config_file = adlc_dir / "config.yml"
    before_entries = sorted(p.name for p in tmp_path.iterdir())

    bad_values = (
        '"frontend/src/**/*.test.ts"',
        "123",
        '[""]',
        '["   "]',
        '[" frontend/src/*.test.ts"]',
        '["frontend/src/*.test.ts "]',
        '["frontend/src/\\0.test.ts"]',
        "[123]",
        "[/frontend/**/*.test.ts]",
        "[../**/*.test.ts]",
        "[frontend/../**/*.test.ts]",
        '["frontend\\\\**\\\\*.test.ts"]',
        "[C:frontend/*.test.ts]",
        "[.]",
        "[..]",
        "[./frontend/*.test.ts]",
        "[frontend/./*.test.ts]",
        "[frontend//*.test.ts]",
        "[frontend/src//]",
        "[frontend/src/**.test.ts]",
        "[frontend/src/a**b.test.ts]",
        "[frontend/src/***/a.test.ts]",
        '["!frontend/src/keep.test.ts"]',
        '["frontend/src/**/*.{test,spec}.ts"]',
    )
    for bad in bad_values:
        config_file.write_text(
            "version: 1\n"
            "checks:\n"
            "  commands:\n"
            "    - name: browser-e2e\n"
            "      command: [echo, ok]\n"
            "      paths: [frontend/src/]\n"
            f"      exclude_paths: {bad}\n",
            encoding="utf-8",
        )
        with pytest.raises(StateError):
            config.load_config(tmp_path)

    assert sorted(p.name for p in tmp_path.iterdir()) == before_entries

    # Control: valid glob patterns, directory prefixes, and literal paths load cleanly.
    valid = (
        "frontend/src/**/*.test.ts",
        "frontend/src/*.test.ts",
        "frontend/src/file?.test.ts",
        "frontend/**/__tests__/",
        "frontend/src/**",
        "**/*.spec.tsx",
        "web/generated/",
        "scripts/db-reset.sh",
        "frontend/src/routes/[id]/page.tsx",
    )
    entries_yaml = "\n".join(f'        - "{entry}"' for entry in valid)
    config_file.write_text(
        "version: 1\n"
        "checks:\n"
        "  commands:\n"
        "    - name: browser-e2e\n"
        "      command: [echo, ok]\n"
        "      paths: [frontend/src/]\n"
        "      exclude_paths:\n"
        f"{entries_yaml}\n",
        encoding="utf-8",
    )
    assert config.load_config(tmp_path).checks[0].exclude_paths == valid


def test_check_enabled_and_pytest_suite_selection_config(tmp_path: Path) -> None:
    """Verify `checks.commands[].enabled` and `checks.pytest.<suite>.selection`
    defaults, accepted values, and fail-closed validation."""
    config_file = tmp_path / ".adlc" / "config.yml"
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text(
        "version: 1\n"
        "checks:\n"
        "  commands:\n"
        "    - name: browser-e2e\n"
        "      command: [echo, ok]\n"
        "      scope: final\n"
        "      enabled: false\n"
        "      paths: [frontend/src/]\n"
        "      invalidate_on: [backend/api/]\n"
        "    - name: lint\n"
        "      command: [echo, lint]\n"
        "  pytest:\n"
        "    unit:\n"
        "      lock: none\n"
        "    integration:\n"
        "      selection: changed-tests\n",
        encoding="utf-8",
    )
    loaded = config.load_config(tmp_path)
    assert loaded.checks[0].enabled is False
    assert loaded.checks[0].paths == ("frontend/src/",)
    assert loaded.checks[0].invalidate_on == ("backend/api/",)
    assert loaded.checks[1].enabled is True
    assert loaded.pytest_suites["unit"].selection == "reach"
    assert loaded.pytest_suites["integration"].selection == "changed-tests"

    config_file.write_text(
        "version: 1\n"
        "checks:\n"
        "  pytest:\n"
        "    integration:\n"
        "      selection: none\n",
        encoding="utf-8",
    )
    assert config.load_config(tmp_path).pytest_suites["integration"].selection == "none"

    for bad_yaml in (
        "version: 1\nchecks:\n  commands:\n    - name: a\n      command: [echo]\n      enabled: 'no'\n",
        "version: 1\nchecks:\n  pytest:\n    integration:\n      selection: partial\n",
    ):
        config_file.write_text(bad_yaml, encoding="utf-8")
        with pytest.raises(StateError):
            config.load_config(tmp_path)



