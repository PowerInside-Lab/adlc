"""The reachability map: what it records, what it selects, and when it gives up.

Every test here defends one property of a mechanism whose only dangerous failure
is silence — a selection that skips a test the change could have broken. So the
fallbacks get as many tests as the selections do.
"""

from __future__ import annotations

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


def test_a_mapped_file_also_selects_the_modules_that_import_it(tmp_path: Path) -> None:
    """AD-418: the recording leaves out import time, so a test that used only a
    dataclass of the changed file had no record and kept its earlier pass."""
    write_fixture_test_map(tmp_path)
    problems = "src/shop/orders/problems.py"
    _write(tmp_path, "src/shop/__init__.py", "from .orders import Problem as Trouble\n")
    _write(tmp_path, "src/shop/orders/__init__.py", "from .problems import Problem\n")
    _write(tmp_path, "src/shop/every/__init__.py", "from ..orders import *\n")
    _write(
        tmp_path,
        "src/shop/star/__init__.py",
        "from ..orders.problems import *\n"
        "import shop.orders.problems as public\nOTHER = 1\n",
    )
    _write(tmp_path, problems, "class Problem: ...\n")
    imports = {
        "recorded": "",
        "direct": "from shop.orders.problems import Problem\n",
        "package": "def test_x():\n    from shop.orders import Problem\n",
        "renamed": "from shop import Trouble\n",
        "wildcard": "from shop.orders import *\nCODE = Problem\n",
        "wildcard_package": "from shop.every import Problem\n",
        "wildcard_with_argument": "from shop.orders import *\nCODE = Problem\n"
        "def show(Problem): ...\n",
        "unrelated": "import shop.orders.prices\n",
        "unrelated_wildcard": "from shop.orders import *\nPRICE = Price\n",
        "attribute": "import shop.star as star\nCODE = star.Problem\n",
        "exported_module": "from shop.star import public\nCODE = public.Problem\n",
        "unrelated_sibling": "from shop.star import OTHER\n",
        "unrelated_attribute": "import shop.star as star\nCODE = star.OTHER\n",
    }
    for name, source in imports.items():
        _write(tmp_path, f"tests/test_{name}.py", source)
    reach.write(
        tmp_path,
        reach.ReachMap(
            head="a" * 40,
            recorded="2026-12-27T00:00:00+00:00",
            modules={
                f"tests/test_{name}.py": frozenset(
                    {problems} if name == "recorded" else ()
                )
                for name in imports
            },
        ),
    )

    selection = reach.select(tmp_path, [problems])

    assert set(selection.unit) == {
        f"tests/test_{name}.py" for name in imports if "unrelated" not in name
    }
    assert not selection.unresolved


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


FIXTURE_CONFTEST = """import pytest

def _build():
    from backend.shop import PRICE
    from backend.tests.double import VALUE
    return PRICE, VALUE

@pytest.fixture
def prepared():
    return _build()

@pytest.fixture
def workspace(prepared):
    return prepared
"""


def _fixture_repository(root: Path, conftest: str) -> set[str]:
    """A helper and a product file that only `backend/tests/conftest.py`
    imports, and the test modules around them."""
    write_fixture_test_map(root)
    for package in ("backend", "backend/tests"):
        _write(root, f"{package}/__init__.py", "")
    _write(root, "backend/shop.py", "PRICE = 1\n")
    _write(root, "backend/tests/double.py", "VALUE = 1\n")
    _write(root, "backend/tests/conftest.py", conftest)
    sources = {
        "requests": "def test_x(prepared): ...\n",
        "chained": "def test_x(workspace): ...\n",
        "marked": "import pytest\npytestmark = pytest.mark.usefixtures('prepared')\n",
        "mark_in_a_name": "import pytest\nprepares = pytest.mark.usefixtures('prepared')\n"
        "@prepares\ndef test_x(): ...\n",
        "inherited_test": "import pytest\nfrom test_unrelated import Base\n"
        "@pytest.mark.usefixtures('prepared')\nclass TestX(Base): ...\n",
        "computed": "def test_x(request):\n"
        "    target = 'prepared'\n    for name in ('tmp_path', target):\n"
        "        request.getfixturevalue(name)\n",
        "defines": "import pytest\n@pytest.fixture\ndef local(prepared): ...\n"
        "@pytest.fixture\ndef other(): ...\n"
        "@pytest.fixture(name='renamed')\ndef build(prepared): ...\n"
        "def test_x(local): ...\n",
        "assigned": "from backend.tests.test_defines import local as _local\n"
        "given = _local\ndef test_x(given): ...\n",
        "imports_renamed": "from backend.tests.test_defines import build\n"
        "def test_x(renamed): ...\n",
        "hidden_name": "from http import client as prepared\n"
        "def test_x(prepared): ...\n",
        "keyword": "def test_x(request):\n"
        "    request.getfixturevalue(argname='prepared')\n",
        "imports": "from backend.tests.test_defines import local\n"
        "def test_x(local): ...\n",
        "unrelated": "from backend.tests.test_defines import other\n"
        "def test_x(tmp_path, other): ...\n",
        "given": "import pytest\n"
        "@pytest.mark.parametrize('prepared', [1], indirect=False)\n"
        "def test_x(prepared): ...\n",
        "default": "def test_x(prepared=None): ...\n",
        "given_to_all": "import pytest\n"
        "pytestmark = pytest.mark.parametrize('prepared', [1])\n"
        "def test_x(prepared): ...\n",
        "given_chain": "import pytest\n"
        "pytestmark = pytest.mark.parametrize('prepared', [1])\n"
        "def test_x(prepared, workspace): ...\n",
        "given_to_one": "import pytest\n"
        "@pytest.mark.parametrize('prepared', [1])\n"
        "def test_x(prepared, workspace): ...\n"
        "def test_y(workspace): ...\n",
        "given_local": "import pytest\n@pytest.fixture\n"
        "def local(request): return request.getfixturevalue('prepared')\n"
        "@pytest.mark.parametrize('prepared', [1])\n"
        "def test_x(prepared, local): ...\n",
        "given_helper": "import pytest\n"
        "def _read(request): return request.getfixturevalue('prepared')\n"
        "@pytest.fixture\ndef local(request): return _read(request)\n"
        "@pytest.mark.parametrize('prepared', [1])\n"
        "def test_x(prepared, local): ...\n",
        "given_stored_mark": "import pytest\n"
        "prepares = pytest.mark.usefixtures('prepared')\n"
        "gives = pytest.mark.parametrize('prepared', [1])\n"
        "@prepares\n@gives\ndef test_x(prepared): ...\n",
        "given_class_fixture": "import pytest\nclass TestX:\n"
        "    @pytest.fixture\n    def local(self, prepared): ...\n"
        "    @pytest.mark.parametrize('prepared', [1])\n"
        "    def test_x(self, prepared, local): ...\n",
        "unused_mark": "import pytest\n"
        "TEST_SETUP = pytest.mark.usefixtures('prepared')\ndef test_x(): ...\n",
        "assigned_method": "def _read(self, prepared): ...\n"
        "class TestX:\n    test_x = _read\n",
        "unpacked_mark": "import pytest\n"
        "direct, through = (\n"
        "    pytest.mark.parametrize('prepared', [1]),\n"
        "    pytest.mark.parametrize('prepared', [1], indirect=True),\n)\n"
        "@through\ndef test_x(prepared): ...\n",
        "built_name": "def test_x(request):\n"
        "    request.getfixturevalue('pre' + 'pared')\n",
        "built_from_parameter": "import pytest\n"
        "@pytest.mark.parametrize('kind', ['pre'])\ndef test_x(request, kind):\n"
        "    request.getfixturevalue(f'{kind}pared')\n",
        "class_fixture": "import pytest\nclass TestX:\n"
        "    @pytest.fixture\n    def local(self, prepared): ...\n"
        "    def test_x(self, local): ...\n",
        "built_class_mark": "import pytest\n"
        "def _prepares(): return pytest.mark.usefixtures('prepared')\n"
        "@_prepares()\nclass TestX:\n    def test_x(self): ...\n",
        "calls_helper": "def _read(request): request.getfixturevalue('prepared')\n"
        "def test_x(request): _read(request)\n",
        "calls_method": "class TestX:\n"
        "    def _read(self, request): request.getfixturevalue('prepared')\n"
        "    def test_x(self, request): self._read(request)\n",
        "made": "def _make():\n"
        "    def test(request): request.getfixturevalue('prepared')\n"
        "    return test\n"
        "test_x = _make()\n",
        "indirect_name": "import pytest\nNAME = 'prepared'\n"
        "@pytest.mark.parametrize('prepared', [1], indirect=[NAME])\n"
        "def test_x(prepared): ...\n",
        "indirect_position": "import pytest\n"
        "@pytest.mark.parametrize('prepared', [1], True)\n"
        "def test_x(prepared): ...\n",
        "comprehension": "target = 'prepared'\ndef test_x(request):\n"
        "    [request.getfixturevalue(target) for target in ('tmp_path', target)]\n",
        "computed_other": "name = 'tmp_path'\ndef test_x(request):\n"
        "    assert request.getfixturevalue(name) != 'prepared'\n",
        "same_name": "def _show(prepared): ...\ndef test_x(): _show('prepared')\n",
        "replaced": "import pytest\n@pytest.fixture\ndef prepared(): ...\n"
        "def test_x(prepared): ...\n",
        "recorded": "",
    }
    for name, source in sources.items():
        _write(root, f"backend/tests/test_{name}.py", source)
    modules = {f"backend/tests/test_{name}.py" for name in sources}
    reach.write(
        root,
        reach.ReachMap(
            head="a" * 40,
            recorded="2026-12-27T00:00:00+00:00",
            modules={
                module: frozenset(
                    {"backend/shop.py"} if module.endswith("_recorded.py") else ()
                )
                for module in modules
            },
        ),
    )
    return modules


def test_an_import_inside_a_fixture_selects_the_modules_that_use_it(
    tmp_path: Path,
) -> None:
    """AD-418: the helper of a shared fixture had no reader, and a product file
    that only a fixture imports lost the tests the map had not recorded."""
    _fixture_repository(tmp_path, FIXTURE_CONFTEST)
    users = {
        f"backend/tests/test_{name}.py"
        for name in (
            "requests",
            "chained",
            "marked",
            "computed",
            "defines",
            "imports",
            "assigned",
            "imports_renamed",
            "hidden_name",
            "keyword",
            "given_to_one",
            "mark_in_a_name",
            "inherited_test",
            "indirect_name",
            "indirect_position",
            "comprehension",
            "calls_helper",
            "calls_method",
            "made",
            "class_fixture",
            "built_class_mark",
            "assigned_method",
            "unpacked_mark",
            "built_name",
            "built_from_parameter",
        )
    }

    helper = reach.select(tmp_path, ["backend/tests/double.py"])
    product = reach.select(tmp_path, ["backend/shop.py"])

    assert set(helper.unit) == users
    assert set(product.unit) == users | {"backend/tests/test_recorded.py"}
    assert not helper.unresolved and not product.unresolved


@pytest.mark.parametrize("name", ["double", "test_shared"])
def test_an_inherited_automatic_fixture_takes_the_nearest_dependency(
    tmp_path: Path, name: str
) -> None:
    """AD-418: an outer automatic fixture runs for a test that requests nothing,
    with the nearer fixture. Only one of these imports the changed helper."""
    independent = "import pytest\n@pytest.fixture\ndef prepared(): ...\n"
    check = "@pytest.fixture(autouse=True)\ndef check(prepared): ...\n"
    dependent = FIXTURE_CONFTEST.replace("tests.double", f"tests.{name}")
    helper = f"backend/tests/{name}.py"
    silent = "backend/tests/api/test_silent.py"
    modules = _fixture_repository(tmp_path, independent + check)
    _write(tmp_path, helper, "VALUE = 1\n")
    _write(tmp_path, "backend/tests/api/conftest.py", dependent)
    _write(tmp_path, silent, "def test_x(): ...\n")

    assert set(reach.select(tmp_path, [helper]).unit) - {helper} == {silent}
    # The last code review runs what `qualified_readers` names.
    assert affected.qualified_readers(tmp_path, [helper]) == (silent,)

    _write(tmp_path, "backend/tests/conftest.py", dependent + check)
    _write(tmp_path, "backend/tests/api/conftest.py", independent)

    selected = set(reach.select(tmp_path, [helper]).unit)
    assert silent not in selected
    # These have their own independent `prepared`, or give a value for it.
    assert modules - selected == {
        f"backend/tests/test_{name}.py"
        for name in (
            "replaced",
            "given",
            "given_to_all",
            "given_chain",
            "given_local",
            "given_helper",
            "given_stored_mark",
            "given_class_fixture",
        )
    }


def test_the_nearest_conftest_decides_which_fixture_a_test_uses(
    tmp_path: Path,
) -> None:
    """AD-418: `backend/tests/api/conftest.py` sorts before its parent, so the
    parent's independent fixture replaced the nearer one that imports the file."""
    _fixture_repository(tmp_path, FIXTURE_CONFTEST)
    independent = "import pytest\n@pytest.fixture\ndef prepared(): ...\n"
    nested = {
        "backend/tests/api/conftest.py": independent,
        "backend/tests/api/test_replaced.py": "def test_x(prepared): ...\n",
        "backend/tests/api/test_chained.py": "def test_x(workspace): ...\n",
        "backend/tests/api/deep/conftest.py": FIXTURE_CONFTEST,
        "backend/tests/api/deep/test_uses.py": "def test_x(prepared): ...\n",
    }
    for path, text in nested.items():
        _write(tmp_path, path, text)

    selection = reach.select(tmp_path, ["backend/shop.py"])

    assert {path for path in selection.unit if "/api/" in path} == {
        "backend/tests/api/deep/test_uses.py"
    }


@pytest.mark.parametrize(
    "shared",
    [
        "@pytest.fixture(autouse=True)\ndef automatic():\n    _build()\n",
        "def pytest_configure(config):\n    _build()\n",
        "SETTINGS = _build()\n",
    ],
    ids=["automatic fixture", "hook", "module level"],
)
def test_conftest_code_that_every_test_runs_keeps_the_directory_of_a_helper(
    tmp_path: Path, shared: str
) -> None:
    """The narrower answer of AD-418 must not drop a test that runs the helper
    without a request; a mapped product file keeps its recording instead."""
    build = FIXTURE_CONFTEST.partition("@pytest.fixture")[0]
    modules = _fixture_repository(tmp_path, build + shared)

    helper = reach.select(tmp_path, ["backend/tests/double.py"])
    product = reach.select(tmp_path, ["backend/shop.py"])

    assert set(helper.unit) == modules
    assert product.unit == ("backend/tests/test_recorded.py",)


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


def test_selection_keeps_historical_and_new_pytest_inputs_separate(tmp_path: Path) -> None:
    # AD-726. A conftest next to a newly added pytest configuration must
    # invalidate retained cases even after selection in an older checkout.
    prior, current = tmp_path / "prior", tmp_path / "current"
    for root in prior, current:
        write_fixture_test_map(root)
        _write(root, "backend/tests/test_widget.py", "")
    _write(prior, "backend/pytest.ini", "[pytest]")
    shared = "backend/conftest.py"
    with config.selection_inputs():
        assert shared in config.load_test_map(prior).always_full
        assert shared not in config.load_test_map(current).always_full

    _write(current, "backend/pytest.ini", "[pytest]")
    with config.selection_inputs():
        assert shared in config.load_test_map(current).always_full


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
