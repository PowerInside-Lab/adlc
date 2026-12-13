"""The reachability map: what it records, what it selects, and when it gives up.

Every test here defends one property of a mechanism whose only dangerous failure
is silence — a selection that skips a test the change could have broken. So the
fallbacks get as many tests as the selections do.
"""

from __future__ import annotations

import ast
import gzip
import json
import subprocess
from pathlib import Path

import pytest

from _repo import write_fixture_test_map
from adlc import affected, config, reach

ACCEPTANCE_TREE = "backend/tests/acceptance/"

MODULES = {
    "backend/tests/integration/test_trackers.py": ["backend/services/trackers.py"],
    "backend/tests/integration/test_projects.py": [
        "backend/api/projects.py",
        "backend/services/trackers.py",
    ],
    "backend/tests/test_lifecycle.py": ["backend/domain/checks/lifecycle.py"],
}


@pytest.fixture
def mapped(tmp_path: Path) -> Path:
    """A repository root holding one recorded map, and every test module the
    map or the reverse map names: a selection drops a module that is gone."""
    write_fixture_test_map(tmp_path)
    tm = config.load_test_map(tmp_path)
    for module in [
        *MODULES,
        *(r for rs in tm.reverse_map.values() for r in rs.readers),
    ]:
        _write(tmp_path, module, "")
    reach.write(
        tmp_path,
        reach.ReachMap(
            head="a" * 40,
            recorded="2026-09-04T00:00:00+00:00",
            modules={m: frozenset(f) for m, f in MODULES.items()},
        ),
    )
    return tmp_path


# --- The writer -------------------------------------------------------------


def test_merging_shards_keeps_a_module_the_run_did_not_execute(
    mapped: Path,
) -> None:
    """A partial run refreshes what it ran and leaves the rest.

    An unrun module's recorded files are still the files it executed the last
    time it ran, so dropping them would make the next selection blind.
    """
    shards = reach.shard_dir(mapped)
    shards.mkdir(parents=True, exist_ok=True)
    (shards / "gw0.json").write_text(
        json.dumps(
            {
                "head": "c" * 40,
                "modules": {
                    "backend/tests/integration/test_trackers.py": ["backend/new.py"]
                },
            }
        )
    )

    merged = reach.merge_shards(mapped)

    assert merged is not None
    assert merged.head == "c" * 40
    assert "backend/tests/test_lifecycle.py" in merged.modules
    assert (
        "backend/new.py" in merged.modules["backend/tests/integration/test_trackers.py"]
    )


# --- The selection ----------------------------------------------------------


def test_the_map_selects_the_modules_that_executed_the_changed_file(
    mapped: Path,
) -> None:
    selection = reach.select(mapped, ["backend/services/trackers.py"])

    assert selection.integration == (
        "backend/tests/integration/test_projects.py",
        "backend/tests/integration/test_trackers.py",
    )
    assert selection.unit == ()


def test_a_changed_test_module_selects_itself(mapped: Path) -> None:
    """Editing a test runs it, whatever the map says it executed."""
    selection = reach.select(mapped, ["backend/tests/test_lifecycle.py"])

    assert selection.unit == ("backend/tests/test_lifecycle.py",)


@pytest.mark.parametrize(
    ("path", "collected"),
    (
        ("backend/tests/test_lifecycle.py", True),
        ("backend/tests/integration/test_trackers.py", True),
        ("tools/cli_tests/test_console.py", True),
        ("backend/tests/fixtures/golden.py", False),
        ("backend/tests/factories.py", False),
        ("backend/tests/acceptance/test_views.py", False),
        ("backend/tests/acceptance/support/api.py", False),
        ("backend/tests/test_data.json", False),
    ),
)
def test_only_a_collected_test_module_is_a_test_module(
    mapped: Path, path: str, collected: bool
) -> None:
    """A helper is source code that its importers read, and an acceptance
    module never joins a parallel run: its preflight stops every worker
    (LT-25)."""
    assert reach.is_test_module(path, root=mapped) is collected


@pytest.mark.parametrize(
    "path",
    (
        "backend/tests/acceptance/test_views.py",
        "backend/tests/acceptance/support/api.py",
        "backend/tests/acceptance/fixtures/template.json",
        "backend/tests/acceptance/conftest.py",
    ),
)
def test_an_acceptance_path_selects_only_its_declared_readers(
    mapped: Path, path: str
) -> None:
    """The reverse map routes the whole tier, Python modules included, to the
    unit and integration modules that import or read it, so no selection ever
    names an acceptance module. No selected run loads the tier, so its conftest
    is no session-start code: one that were would drop the tier's readers from
    the qualified readers of the delivery check."""
    assert not reach.is_session_start(path, root=mapped)
    selection = reach.select(mapped, [path])

    readers = config.load_test_map(mapped).reverse_map[ACCEPTANCE_TREE].readers
    assert "backend/tests/test_acceptance_support.py" in readers
    assert selection.unit == tuple(
        sorted(m for m in readers if "/integration/" not in m)
    )
    assert selection.integration == tuple(
        sorted(m for m in readers if "/integration/" in m)
    )
    assert not [m for m in selection.unit if reach.is_acceptance(m, root=mapped)]


def test_a_non_python_file_selects_its_declared_readers(mapped: Path) -> None:
    """The map cannot record a catalog read: coverage executes no line of it."""
    selection = reach.select(mapped, ["docs/scenario-catalog.md"])

    assert (
        selection.unit
        == config.load_test_map(mapped).reverse_map["docs/scenario-catalog.md"].readers
    )


# --- The fallbacks, each stated ---------------------------------------------


@pytest.mark.parametrize(
    ("path", "suites"),
    [
        ("backend/tests/integration/conftest.py", ("integration",)),
        ("backend/conftest.py", ("unit", "integration")),
        ("backend/tests/conftest.py", ("unit", "integration")),
        ("backend/tests/new_area/conftest.py", ("unit", "integration")),
        ("tools/cli_tests/conftest.py", ("unit",)),
    ],
)
def test_a_conftest_is_unresolved_for_the_suites_that_load_it(
    mapped: Path, path: str, suites: tuple[str, ...]
) -> None:
    selection = reach.select(mapped, [path])

    assert set(selection.unresolved) == {path}
    assert selection.unresolved[path][0] == suites


def test_one_unresolved_path_keeps_the_readers_of_the_others(mapped: Path) -> None:
    selection = reach.select(
        mapped, ["backend/services/trackers.py", "tools/cli/__main__.py"]
    )

    assert selection.integration == (
        "backend/tests/integration/test_projects.py",
        "backend/tests/integration/test_trackers.py",
    )
    assert set(selection.unresolved) == {"tools/cli/__main__.py"}
    suites, _reason = selection.unresolved["tools/cli/__main__.py"]
    assert suites == ("unit", "integration")


def test_a_harness_helper_reaches_the_tests_its_conftest_loads_for(
    tmp_path: Path,
) -> None:
    """`backend/tests/conftest.py` leaves the whole-tier list: a helper it
    imports reaches every test module under `backend/tests/`."""
    write_fixture_test_map(tmp_path)
    _write(tmp_path, "backend/tests/harness/__init__.py", "")
    _write(tmp_path, "backend/tests/harness/session.py", "")
    _write(
        tmp_path,
        "backend/tests/conftest.py",
        "import backend.tests.harness.session\n",
    )
    _write(tmp_path, "backend/tests/test_x.py", "import json\n")
    _write(tmp_path, "backend/tests/integration/test_y.py", "import json\n")
    reach.write(
        tmp_path,
        reach.ReachMap(
            head="a" * 40,
            recorded="2026-09-04T00:00:00+00:00",
            modules={
                "backend/tests/test_x.py": frozenset(),
                "backend/tests/integration/test_y.py": frozenset(),
            },
        ),
    )

    selection = reach.select(tmp_path, ["backend/tests/harness/session.py"])

    assert selection.unresolved == {}
    assert selection.unit == ("backend/tests/test_x.py",)
    assert selection.integration == ("backend/tests/integration/test_y.py",)


def _schema_repository(root: Path) -> None:
    """One table, its model, its repository, and the tests around them."""
    write_fixture_test_map(root)
    _write(
        root,
        "backend/db/models/widget.py",
        'class WidgetModel:\n    __tablename__ = "widget"\n',
    )
    _write(
        root, "backend/db/models/other.py", 'class O:\n    __tablename__ = "other"\n'
    )
    _write(
        root,
        "backend/db/repositories/widgets.py",
        "from backend.db.models.widget import WidgetModel\n",
    )
    _write(root, "backend/tests/test_names_it.py", 'TABLE = "widget"\n')
    _write(
        root,
        "backend/tests/integration/test_imports_repository.py",
        "from backend.db.repositories.widgets import X\n",
    )
    _write(root, "backend/tests/test_unrelated.py", 'TABLE = "other"\n')
    reach.write(
        root,
        reach.ReachMap(
            head="a" * 40,
            recorded="2026-09-04T00:00:00+00:00",
            modules={
                "backend/tests/integration/test_imports_repository.py": frozenset()
            },
        ),
    )


def test_a_migration_selects_the_readers_of_the_tables_it_names(
    tmp_path: Path,
) -> None:
    _schema_repository(tmp_path)
    # A table named only inside SQL text still counts.
    _write(
        tmp_path,
        "backend/alembic/versions/001_x.py",
        'def upgrade():\n    op.execute("ALTER TABLE widget ADD COLUMN x int")\n',
    )

    selection = reach.select(tmp_path, ["backend/alembic/versions/001_x.py"])

    assert selection.unresolved == {}
    assert selection.unit == ("backend/tests/test_names_it.py",)
    assert selection.integration == (
        "backend/tests/integration/test_imports_repository.py",
    )


def test_a_migration_that_names_no_known_table_blocks_the_integration_suite(
    tmp_path: Path,
) -> None:
    _schema_repository(tmp_path)
    _write(tmp_path, "backend/alembic/versions/002_x.py", "def upgrade():\n    pass\n")

    selection = reach.select(tmp_path, ["backend/alembic/versions/002_x.py"])

    assert set(selection.unresolved) == {"backend/alembic/versions/002_x.py"}
    assert selection.unresolved["backend/alembic/versions/002_x.py"][0] == (
        "integration",
    )


def test_a_model_module_adds_the_readers_of_its_tables(tmp_path: Path) -> None:
    _schema_repository(tmp_path)

    selection = reach.select(tmp_path, ["backend/db/models/widget.py"])

    assert "backend/tests/test_names_it.py" in selection.unit
    assert (
        "backend/tests/integration/test_imports_repository.py" in selection.integration
    )


def test_a_missing_map_refuses_to_select(tmp_path: Path) -> None:
    with pytest.raises(reach.ReachError):
        reach.select(tmp_path, ["backend/services/trackers.py"])


def test_an_unmapped_non_python_path_nothing_names_is_unresolved(
    mapped: Path,
) -> None:
    selection = reach.select(mapped, ["envs_files/api/api.Dockerfile"])

    suites, _reason = selection.unresolved["envs_files/api/api.Dockerfile"]
    assert suites == ("unit", "integration")


def _write(root: Path, relative: str, text: str) -> None:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def test_an_unmapped_data_file_selects_the_modules_that_name_it(
    mapped: Path,
) -> None:
    """The data-file gap: a fixture no entry maps sent a whole run to both
    suites for 24 to 38 minutes. A test module that names it is its reader,
    and a helper that names it reads it for the modules the map saw run it."""
    _write(
        mapped,
        "backend/tests/test_payloads.py",
        'FIXTURES = Path(__file__).parent / "fixtures"\n'
        'PAYLOAD = FIXTURES / "google" / "payload.json"\n',
    )
    _write(
        mapped,
        "backend/domain/checks/lifecycle.py",
        'RULES = "backend/domain/checks/rules.yml"\n',
    )

    payload = reach.select(mapped, ["backend/tests/fixtures/google/payload.json"])
    rules = reach.select(mapped, ["backend/domain/checks/rules.yml"])

    assert payload.unit == ("backend/tests/test_payloads.py",)
    assert payload.integration == ()
    assert not payload.unresolved
    assert rules.unit == ("backend/tests/test_lifecycle.py",)


def test_a_namer_the_map_has_not_seen_leaves_the_path_unresolved(mapped: Path) -> None:
    _write(mapped, "backend/core/loader.py", 'DATA = "backend/core/data.json"\n')

    selection = reach.select(mapped, ["backend/core/data.json"])

    assert "backend/core/data.json" in selection.unresolved


def test_a_new_python_file_selects_through_its_direct_importers(
    tmp_path: Path,
) -> None:
    """Every feature adds a module. Running the whole tier for each would give
    the phase back to the ordinary case, so the importers stand in for it."""
    write_fixture_test_map(tmp_path)
    (tmp_path / "backend" / "services").mkdir(parents=True)
    (tmp_path / "backend" / "services" / "existing.py").write_text(
        "from backend.services.fresh import thing\n"
    )
    (tmp_path / "backend" / "services" / "fresh.py").write_text("thing = 1\n")
    _write(tmp_path, "backend/tests/integration/test_existing.py", "")
    reach.write(
        tmp_path,
        reach.ReachMap(
            head="a" * 40,
            recorded="2026-09-04T00:00:00+00:00",
            modules={
                "backend/tests/integration/test_existing.py": frozenset(
                    {"backend/services/existing.py"}
                )
            },
        ),
    )

    selection = reach.select(tmp_path, ["backend/services/fresh.py"])

    assert selection.integration == ("backend/tests/integration/test_existing.py",)


def test_a_new_console_module_selects_its_importing_test(tmp_path: Path) -> None:
    write_fixture_test_map(tmp_path)
    _write(tmp_path, "tools/console/fresh.py", "thing = 1\n")
    _write(
        tmp_path,
        "tools/cli_tests/test_console.py",
        "from tools.console.fresh import thing\n",
    )
    _write(tmp_path, "backend/tests/integration/test_other.py", "")
    reach.write(
        tmp_path,
        reach.ReachMap(
            head="a" * 40,
            recorded="2026-09-04T00:00:00+00:00",
            modules={
                "tools/cli_tests/test_console.py": frozenset(),
                "backend/tests/integration/test_other.py": frozenset(),
            },
        ),
    )

    selection = reach.select(tmp_path, ["tools/console/fresh.py"])

    assert selection.unit == ("tools/cli_tests/test_console.py",)
    assert not selection.unresolved


def test_a_new_python_file_nothing_imports_is_unresolved(mapped: Path) -> None:
    selection = reach.select(mapped, ["backend/services/orphan.py"])

    assert "backend/services/orphan.py" in selection.unresolved


def test_a_mixed_change_respects_a_standalone_python_worker(mapped: Path) -> None:
    """Changing a script alongside the worker used to defer both suites (issue 669)."""
    worker = "backend/scripts/worker.py"
    script = "scripts/check.sh"
    reader = "backend/tests/test_lifecycle.py"
    entries = {worker: {"readers": [], "declared_only": True}, script: [reader]}
    write_fixture_test_map(mapped, overrides={"reverse_map": entries})
    _write(mapped, worker, "")

    selection = reach.select(mapped, [worker, script])

    assert not selection.unresolved
    assert selection.unit == (reader,)
    assert selection.integration == ()


# --- The naming search ------------------------------------------------------


@pytest.fixture(scope="module")
def synthetic_index(tmp_path_factory: pytest.TempPathFactory) -> reach.SourceIndex:
    root = tmp_path_factory.mktemp("reach-naming-index")
    write_fixture_test_map(root)
    _write(root, "backend/.env.example", "PORT=8100\n")
    _write(
        root,
        "backend/tests/test_docker_build_context.py",
        'ENV = "backend/.env.example"\n',
    )
    _write(
        root,
        "backend/tests/fixtures/provider_payloads/google/litellm_object.json",
        "{}\n",
    )
    _write(
        root,
        "backend/tests/test_phase7_litellm_port.py",
        'FIXTURE = "backend/tests/fixtures/provider_payloads/google/litellm_object.json"\n',
    )
    _write(root, "tools/cli/templates/demo.json", "{}\n")
    _write(
        root,
        "tools/cli/loader.py",
        'from pathlib import Path\ndef load(root: Path):\n    return list((root / "templates").glob("*.json"))\n',
    )
    return reach.source_index(root)


#: (case, path, the exact modules that name it).
NAMED_READERS: tuple[tuple[str, str, frozenset[str]], ...] = (
    (
        "the environment template",
        "backend/.env.example",
        frozenset({"backend/tests/test_docker_build_context.py"}),
    ),
    (
        "a provider payload fixture",
        "backend/tests/fixtures/provider_payloads/google/litellm_object.json",
        frozenset({"backend/tests/test_phase7_litellm_port.py"}),
    ),
    ("an invented name", "backend/tests/fixtures/no-such-file.json", frozenset()),
)


@pytest.mark.parametrize(
    ("case", "path", "named"), NAMED_READERS, ids=[row[0] for row in NAMED_READERS]
)
def test_the_naming_search_finds_exactly_the_modules_that_name_a_file(
    synthetic_index: reach.SourceIndex, case: str, path: str, named: frozenset[str]
) -> None:
    assert reach.naming_modules(synthetic_index, path) == named, case


def test_an_excluded_directory_does_not_hide_a_read_inside_it(
    tmp_path: Path,
) -> None:
    """`tools/persona_harness/report.py` names `docs/features/` only to
    exclude it, and the reverse map has no entry for that directory. Its
    mention-only exception excuses that exact literal, never a file inside it:
    a later read there must still select the tests that run the module."""
    module = "tools/persona_harness/report.py"
    excluded = "docs/features/"
    read = "docs/features/other/spec.md"
    write_fixture_test_map(tmp_path)
    tm = config.load_test_map(tmp_path)
    assert (module, excluded) in tm.mention_only_root_file_references
    assert excluded not in tm.reverse_map
    assert reach.is_mention_only(module, excluded, root=tmp_path)
    assert not reach.is_mention_only(module, read, root=tmp_path)
    _write(tmp_path, module, f"EXCLUDED = {excluded!r}\nPath({read!r}).read_text()\n")
    assert reach.naming_modules(reach.source_index(tmp_path), read) == {module}


def test_a_file_read_only_by_directory_iteration_keeps_the_whole_suite(
    synthetic_index: reach.SourceIndex,
) -> None:
    """The console loads its templates with a glob and its tests name a
    template by its stem, so no module names the file: the search finds no
    reader, and selecting nothing would skip every test the template feeds."""
    template = "tools/cli/templates/demo.json"

    assert reach.naming_modules(synthetic_index, template) == set()
    assert reach.reading_test_modules(synthetic_index, template) is None


def test_a_python_file_is_read_by_its_importers_through_other_modules(
    tmp_path: Path,
) -> None:
    """A test that imports the console reads the renderer the console
    imports; a test that runs the module with `python -m` names it."""
    write_fixture_test_map(tmp_path)
    _write(tmp_path, "tools/__init__.py", "")
    _write(tmp_path, "tools/console/__init__.py", "")
    _write(tmp_path, "tools/console/render.py", "WIDTH = 80\n")
    _write(tmp_path, "tools/console/app.py", "from .render import WIDTH\n")
    _write(tmp_path, "tools/runner.py", "")
    _write(
        tmp_path,
        "tools/cli_tests/test_app.py",
        "from tools.console import app\n",
    )
    _write(
        tmp_path,
        "backend/tests/test_runner.py",
        'ARGV = ["python", "-m", "tools.runner"]\n',
    )
    _write(tmp_path, "backend/tests/test_other.py", "import json\n")
    index = reach.source_index(tmp_path)

    assert reach.reading_test_modules(index, "tools/console/render.py") == (
        "tools/cli_tests/test_app.py",
    )
    assert reach.reading_test_modules(index, "tools/runner.py") == (
        "backend/tests/test_runner.py",
    )


def test_content_reads_follow_called_helpers_and_aliases_without_bootstrap(
    tmp_path: Path,
) -> None:
    write_fixture_test_map(tmp_path)
    _write(tmp_path, "backend/pages.py", "PAGES = {'one': 'text'}\n")
    _write(
        tmp_path,
        "backend/guide.py",
        "from .pages import PAGES as TEXT\ndef pages():\n    return TEXT\ndef unrelated():\n    return 42\n",
    )
    _write(tmp_path, "backend/export.py", "from .guide import pages as published\n")
    _write(
        tmp_path,
        "backend/start.py",
        "from .guide import pages\ndef construct():\n    return pages()\nready = construct()\n",
    )
    reader = "backend/tests/test_reader.py"
    unrelated = "backend/tests/test_unrelated.py"
    bootstrap = "backend/tests/test_bootstrap.py"
    _write(
        tmp_path,
        reader,
        "from backend.export import published\nalias = published\ndef test_content():\n    assert alias()\n",
    )
    _write(
        tmp_path,
        unrelated,
        "from backend.guide import unrelated, pages\ndef test_number():\n    unused = lambda: pages()\n    assert unrelated() == 42\n",
    )
    _write(
        tmp_path,
        bootstrap,
        "from backend.start import ready\ndef test_ready():\n    assert bool(ready)\n",
    )
    index = reach.source_index(tmp_path)
    candidates = reach.reading_test_modules(index, "backend/pages.py")
    assert set(candidates or ()) == {reader, unrelated, bootstrap}
    assert reach.content_readers(index, {"backend/pages.py": candidates or ()}) == (
        reader,
    )


def test_content_reads_preserve_arguments_direct_reads_and_call_after_load(
    tmp_path: Path,
) -> None:
    write_fixture_test_map(tmp_path)
    _write(tmp_path, "backend/payload.json", "{}")
    _write(
        tmp_path,
        "backend/helper.py",
        "from pathlib import Path\ndef load():\n    return Path('backend/payload.json').read_text()\nDATA = Path('backend/payload.json').read_bytes()\n",
    )
    modules = {
        "helper": "from backend.helper import load\ndef test_content():\n    reference = load\n    wrapper = lambda: load()\n    assert wrapper()\n",
        "direct": "from backend.helper import DATA\ndef test_content():\n    assert DATA\n",
        "arguments": "from pathlib import Path\ndef test_content():\n    assert unknown(Path('backend/payload.json').read_text())\n",
        "annotation": "from pathlib import Path\ndef test_content():\n    x: Path('backend/payload.json').read_text() = 1\n    assert x\n",
        "mention": "def test_content():\n    assert 'backend/payload.json'\n",
        "writer": "def test_content():\n    open('backend/payload.json', 'w')\n",
        "deferred": "from pathlib import Path\nDATA = apply(lambda: Path('backend/payload.json').read_text())\ndef test_content():\n    assert DATA\n",
    }
    for name, source in modules.items():
        _write(tmp_path, f"backend/tests/test_{name}.py", source)
    index = reach.source_index(tmp_path)
    assert reach.content_readers(
        index,
        {"backend/payload.json": [f"backend/tests/test_{name}.py" for name in modules]},
    ) == tuple(
        sorted(
            f"backend/tests/test_{name}.py"
            for name in ("helper", "direct", "arguments")
        )
    )


def test_content_reads_terminate_import_cycles_and_respect_the_bound(
    tmp_path: Path,
) -> None:
    write_fixture_test_map(tmp_path)
    _write(tmp_path, "backend/payload.py", "VALUE = 3\n")
    _write(
        tmp_path,
        "backend/first.py",
        "from .second import second\ndef first(item=None):\n    item = item.parent\n    item()\n    return second()\n",
    )
    _write(
        tmp_path,
        "backend/second.py",
        "from .first import first\nfrom .payload import VALUE\ndef second():\n    first()\n    return VALUE\n",
    )
    module = "backend/tests/test_cycle.py"
    _write(
        tmp_path,
        module,
        "from backend.first import first\ndef test_value():\n    assert first()\n",
    )
    index = reach.source_index(tmp_path)
    assert reach.content_readers(index, {"backend/payload.py": [module]}) == (module,)
    assert reach.content_readers(index, {"backend/payload.py": []}) == ()


def test_guide_content_qualifies_its_reader_without_health_initialization(
    tmp_path: Path,
) -> None:
    write_fixture_test_map(tmp_path)
    _write(tmp_path, "backend/__init__.py", "")
    _write(tmp_path, "backend/mcp_server/__init__.py", "")
    _write(tmp_path, "backend/mcp_server/guide_pages.py", "PAGES = {'intro': 'hi'}\n")
    _write(
        tmp_path,
        "backend/main.py",
        "from backend.mcp_server.guide_pages import PAGES\n"
        "def create_app():\n"
        "    return {'pages': PAGES, 'health': 'ok'}\n"
        "app = create_app()\n"
        "def health():\n"
        "    return 'ok'\n",
    )
    _write(
        tmp_path,
        "backend/tests/test_mcp_guided_list.py",
        "from backend.mcp_server.guide_pages import PAGES\n"
        "def test_guides():\n"
        "    assert PAGES\n",
    )
    _write(
        tmp_path,
        "backend/tests/test_health.py",
        "from backend.main import app, health\n"
        "def test_health():\n"
        "    assert health() == 'ok' and app is not None\n",
    )
    index = reach.source_index(tmp_path)
    candidates = reach.reading_test_modules(index, "backend/mcp_server/guide_pages.py")
    readers = reach.content_readers(
        index, {"backend/mcp_server/guide_pages.py": candidates or ()}
    )
    assert "backend/tests/test_mcp_guided_list.py" in readers
    assert "backend/tests/test_health.py" not in readers


def test_a_map_with_no_integration_module_runs_that_suite_whole(
    tmp_path: Path,
) -> None:
    """`make test` alone rebuilds a map of unit modules only; for the
    integration suite that is a missing map, not an answer."""
    write_fixture_test_map(tmp_path)
    _write(tmp_path, "backend/tests/test_lifecycle.py", "")
    reach.write(
        tmp_path,
        reach.ReachMap(
            head="a" * 40,
            recorded="2026-09-04T00:00:00+00:00",
            modules={
                "backend/tests/test_lifecycle.py": frozenset(
                    {"backend/domain/checks/lifecycle.py"}
                )
            },
        ),
    )

    selection = reach.select(tmp_path, ["backend/domain/checks/lifecycle.py"])

    assert selection.integration_unresolved
    assert selection.unit == ("backend/tests/test_lifecycle.py",)
    assert selection.integration == ()


def test_a_path_built_a_segment_at_a_time_is_named_whole() -> None:
    tree = ast.parse(
        "ROOT / 'docs' / 'operations' / 'x.md'\n"
        "Path('docs') / 'catalog.md'\n"
        "FIXTURES / host / 'payload.json'\n"
        "TEXT = 'see `docs/y.md`.'\n"
        "def f():\n"
        '    """Cites docs/z.md in prose."""\n'
    )

    names = reach.named_paths(tree)

    assert {"docs/operations/x.md", "docs/catalog.md", "payload.json"} <= names
    assert "docs/y.md" in names
    assert "docs" not in names and "operations" not in names
    assert "docs/z.md" not in names, "a docstring is prose"


def test_a_map_survives_only_changes_outside_its_reader_inputs(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    write_fixture_test_map(tmp_path)
    _write(tmp_path, "backend/tests/test_case.py", "def test_case():\n    pass\n")
    _write(tmp_path, ".dockerignore", "old\n")
    _write(tmp_path, "docs/archive_docs/unread.py", "VALUE = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "base",
        ],
        cwd=tmp_path,
        check=True,
    )
    head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True
    ).strip()
    reach.write(
        tmp_path, reach.ReachMap(head=head, recorded="2026-10-31T00:00:00Z", modules={})
    )
    _write(tmp_path, ".dockerignore", "new\n")
    assert reach.map_inputs_unchanged(tmp_path, affected.tree_hash(tmp_path, "fixture"))
    _write(tmp_path, "backend/tests/test_added.py", "def test_added():\n    pass\n")
    assert not reach.map_inputs_unchanged(
        tmp_path, affected.tree_hash(tmp_path, "fixture")
    )
    assert not reach.map_inputs_unchanged(tmp_path, "unknown")


# --- Remote ref sync (refs/adlc/reach) --------------------------------------


def _init_origin_and_clones(tmp_path: Path) -> tuple[Path, Path, Path]:
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    seed = tmp_path / "clone_a"
    subprocess.run(["git", "clone", "-q", str(origin), str(seed)], check=True)
    _write(seed, "README.md", "hi\n")
    subprocess.run(["git", "add", "-A"], cwd=seed, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "init",
        ],
        cwd=seed,
        check=True,
    )
    subprocess.run(["git", "push", "-q", "origin", "HEAD"], cwd=seed, check=True)
    clone_b = tmp_path / "clone_b"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone_b)], check=True)
    return origin, seed, clone_b


def test_remote_reach_publish_and_sync_round_trip(tmp_path: Path) -> None:
    """Publishing on one clone syncs the exact reachability map to another clone."""
    _, clone_a, clone_b = _init_origin_and_clones(tmp_path)

    # Fail-open when origin has no refs/adlc/reach yet.
    assert reach.sync_from_origin(clone_b) is False
    assert not reach.map_path(clone_b).exists()

    original = reach.ReachMap(
        head="a" * 40,
        recorded="2026-12-10T10:00:00+00:00",
        modules={m: frozenset(f) for m, f in MODULES.items()},
    )
    reach.write(clone_a, original)

    commit_sha = reach.publish_remote(clone_a)
    assert len(commit_sha) == 40
    # Repeat publish with identical map is a no-op.
    assert reach.publish_remote(clone_a) == "unchanged"

    assert reach.sync_from_origin(clone_b) is True
    synced = reach.load(clone_b)
    assert synced == original
    # Repeat sync when already up to date returns False.
    assert reach.sync_from_origin(clone_b) is False


def test_remote_reach_preserves_newer_local_and_merges_on_publish(
    tmp_path: Path,
) -> None:
    """A newer local map is never overwritten by sync, and publish merges newer remote modules."""
    _, clone_a, clone_b = _init_origin_and_clones(tmp_path)

    older = reach.ReachMap(
        head="a" * 40,
        recorded="2026-12-10T10:00:00+00:00",
        modules={"tests/test_a.py": frozenset({"src/a.py"})},
    )
    newer = reach.ReachMap(
        head="b" * 40,
        recorded="2026-12-10T12:00:00+00:00",
        modules={"tests/test_b.py": frozenset({"src/b.py"})},
    )
    reach.write(clone_a, newer)
    reach.publish_remote(clone_a)

    # Clone B has an even newer local map -> sync must not downgrade it.
    newest = reach.ReachMap(
        head="c" * 40,
        recorded="2026-12-10T14:00:00+00:00",
        modules={"tests/test_c.py": frozenset({"src/c.py"})},
    )
    reach.write(clone_b, newest)
    assert reach.sync_from_origin(clone_b) is False
    assert reach.load(clone_b) == newest

    # Now give clone B an older local map and publish -> merges union of remote + local.
    reach.write(clone_b, older)
    merged_sha = reach.publish_remote(clone_b)
    assert len(merged_sha) == 40
    merged = reach.load(clone_b)
    assert merged is not None
    assert "tests/test_a.py" in merged.modules
    assert "tests/test_b.py" in merged.modules


def test_reach_cli_publish_and_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`./adlc reach publish` and `./adlc reach sync` operate through control.main."""
    from adlc import control

    _, clone_a, clone_b = _init_origin_and_clones(tmp_path)
    (clone_a / ".adlc").mkdir()
    (clone_b / ".adlc").mkdir()
    original = reach.ReachMap(
        head="d" * 40,
        recorded="2026-12-10T15:00:00+00:00",
        modules={"tests/test_cli.py": frozenset({"src/cli.py"})},
    )
    reach.write(clone_a, original)

    monkeypatch.chdir(clone_a)
    assert control.main(["reach", "publish"]) == 0
    assert "published reachability map" in capsys.readouterr().out

    monkeypatch.chdir(clone_b)
    assert control.main(["reach", "sync"]) == 0
    assert "reachability map updated from origin" in capsys.readouterr().out
    assert reach.load(clone_b) == original


def test_remote_reach_publish_preserves_unrun_modules_and_handles_iso_formats(
    tmp_path: Path,
) -> None:
    """A newer partial map keeps remote modules it did not run, and ISO-8601 comparison parses instants."""
    _, clone_a, clone_b = _init_origin_and_clones(tmp_path)

    full_map = reach.ReachMap(
        head="a" * 40,
        recorded="2026-12-10T10:00:00Z",
        modules={
            "tests/test_a.py": frozenset({"src/app.py"}),
            "tests/test_b.py": frozenset({"src/app.py"}),
        },
    )
    reach.write(clone_a, full_map)
    reach.publish_remote(clone_a)

    # Clone B has a fractional-second newer partial map containing only test_a.
    partial_newer = reach.ReachMap(
        head="a" * 40,
        recorded="2026-12-10T10:00:00.1Z",
        modules={"tests/test_a.py": frozenset({"src/app.py", "src/extra.py"})},
    )
    reach.write(clone_b, partial_newer)
    # Sync must see local (10:00:00.1Z) is newer than remote (10:00:00Z).
    assert reach.sync_from_origin(clone_b) is False

    # Publish must keep test_b from origin while updating test_a.
    sha = reach.publish_remote(clone_b)
    assert len(sha) == 40
    published = reach.load(clone_b)
    assert set(published.modules) == {"tests/test_a.py", "tests/test_b.py"}
    assert "src/extra.py" in published.modules["tests/test_a.py"]


def test_remote_reach_fail_open_on_corrupt_blob_and_unreachable_origin(
    tmp_path: Path,
) -> None:
    """Corrupt gzip blobs fail open on sync; unreachable origin raises ReachError on publish."""
    _, clone_a, clone_b = _init_origin_and_clones(tmp_path)
    original = reach.ReachMap(
        head="e" * 40,
        recorded="2026-12-10T16:00:00+00:00",
        modules={"tests/test_a.py": frozenset({"src/a.py"})},
    )
    reach.write(clone_a, original)
    reach.publish_remote(clone_a)

    # Point origin to a broken path: sync fails open, publish raises ReachError (never stale 'unchanged').
    subprocess.run(
        ["git", "remote", "set-url", "origin", str(tmp_path / "missing.git")],
        cwd=clone_a,
        check=True,
    )
    assert reach.sync_from_origin(clone_a) is False
    with pytest.raises(reach.ReachError, match="could not fetch"):
        reach.publish_remote(clone_a)

    # Push a truncated gzip blob to origin's refs/adlc/reach and verify sync fails open.
    truncated = gzip.compress(b'{"head":"x"}')[:-4]
    blob = subprocess.check_output(
        ["git", "hash-object", "-w", "--stdin"], cwd=clone_b, input=truncated
    ).decode().strip()
    tree = subprocess.check_output(
        ["git", "mktree"],
        cwd=clone_b,
        input=f"100644 blob {blob}\t{reach.REMOTE_BLOB_NAME}\n".encode(),
    ).decode().strip()
    commit = subprocess.check_output(
        ["git", "commit-tree", tree, "-m", "corrupt"],
        cwd=clone_b,
        env={
            **subprocess.os.environ,
            "GIT_AUTHOR_NAME": "T",
            "GIT_AUTHOR_EMAIL": "t@invalid",
            "GIT_COMMITTER_NAME": "T",
            "GIT_COMMITTER_EMAIL": "t@invalid",
        },
    ).decode().strip()
    subprocess.run(
        ["git", "push", "--force", "-q", "origin", f"{commit}:{reach.REMOTE_REACH_REF}"],
        cwd=clone_b,
        check=True,
    )
    assert reach.sync_from_origin(clone_b) is False
