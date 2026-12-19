"""The import rules of Part D1b for `prices.py` and `f1facts.py`, checked on the syntax trees of the files (no module is
imported).

RULES (brief zf1-03 Part D1b, item 3)
- `prices` imports, of `horizon.zf1`, only `data`, `lock` and `accumulate`, and from outside only the standard library,
  numpy and pyarrow, with the dotted names of pyarrow inside `pyarrow`, `pyarrow.compute` and `pyarrow.parquet`, each
  imported as a plain `import` statement (a `from pyarrow import X` form is refused).
- `f1facts` imports only the standard library, and no module of `horizon` (`horizon.zf1` and `horizon.f1` alike).
- No module of `horizon/zf1/` other than `run_study` imports `f1facts` (in Part D1b `run_study` does not exist, so none
  does).
Each rule has a self-test that it rejects what it names.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from tests.test_horizon_zf1_a0_imports import INIT, STDLIB, imported, outside_dotted, outside_names, zf1_edges

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "horizon" / "zf1"
PRICES_EDGES = {"data", "lock", "accumulate"}
PRICES_OUTSIDE = {"numpy", "pyarrow"}
PRICES_PYARROW = {"pyarrow", "pyarrow.compute", "pyarrow.parquet"}
F1FACTS = "f1facts"
F1FACTS_IMPORTER = "run_study"
MODULES = {"data", "lock", "accumulate", "fields", "prices", F1FACTS, F1FACTS_IMPORTER, INIT}


def prices_problems(source: str, modules: set[str] = MODULES) -> list[str]:
    """What a source text imports that `prices.py` may not."""
    found = imported(source)
    edges = zf1_edges(found, modules)
    outside = outside_names(found)
    dotted = outside_dotted(found)
    problems: list[str] = []
    if edges - PRICES_EDGES:
        problems.append(f"imports {sorted(edges - PRICES_EDGES)} of horizon.zf1")
    if outside - STDLIB - PRICES_OUTSIDE:
        problems.append(f"imports {sorted(outside - STDLIB - PRICES_OUTSIDE)} from outside")
    from_pyarrow = {d for d in dotted if d.split(".")[0] == "pyarrow"}
    if from_pyarrow - PRICES_PYARROW:
        problems.append(f"imports {sorted(from_pyarrow - PRICES_PYARROW)} of pyarrow")
    for module, names in found:
        if module.split(".")[0] == "pyarrow" and names:
            problems.append("takes a name from pyarrow with a from-import")
    return problems


def f1facts_problems(source: str, modules: set[str] = MODULES) -> list[str]:
    """What a source text imports that `f1facts.py` may not."""
    found = imported(source)
    edges = zf1_edges(found, modules)
    outside = outside_names(found)
    problems: list[str] = []
    if edges:
        problems.append(f"imports {sorted(edges)} of horizon.zf1")
    if outside - STDLIB:
        problems.append(f"imports {sorted(outside - STDLIB)} from outside the standard library")
    return problems


def f1facts_importers(graph: Mapping[str, set[str]]) -> list[str]:
    """The modules other than the allowed importer (and `f1facts` itself) that import `f1facts`."""
    return sorted(name for name, edges in graph.items() if F1FACTS in edges and name not in (F1FACTS_IMPORTER, F1FACTS))


def package_sources() -> dict[str, str]:
    return {path.stem: path.read_text(encoding="utf-8") for path in sorted(PACKAGE_DIR.glob("*.py"))}


# ---------------------------------------------------------------- the real package


def test_the_walk_sees_both_new_modules() -> None:
    sources = package_sources()
    assert {"prices", F1FACTS} <= set(sources)


def test_prices_obeys_its_import_rule() -> None:
    source = package_sources()["prices"]
    assert prices_problems(source, set(package_sources()) | {INIT}) == []
    found = imported(source)
    edges = zf1_edges(found, set(package_sources()) | {INIT})
    assert edges == PRICES_EDGES
    assert {d for d in outside_dotted(found) if d.split(".")[0] == "pyarrow"} == PRICES_PYARROW
    assert {"numpy", "pyarrow"} <= outside_names(found)


def test_f1facts_imports_only_the_standard_library_and_nothing_of_horizon() -> None:
    source = package_sources()["f1facts"]
    assert f1facts_problems(source, set(package_sources()) | {INIT}) == []
    assert outside_names(imported(source)) <= STDLIB
    assert not any(module.split(".")[0] == "horizon" for module, _names in imported(source))


def test_no_module_but_the_allowed_importer_imports_f1facts() -> None:
    modules = set(package_sources()) | {INIT}
    graph = {name: zf1_edges(imported(text), modules) for name, text in package_sources().items()}
    assert F1FACTS in graph
    assert f1facts_importers(graph) == []


# ---------------------------------------------------------------- self-tests


def test_the_prices_rule_accepts_what_it_allows() -> None:
    allowed = (
        "import datetime as dt\nimport numpy as np\nimport pyarrow as pa\nimport pyarrow.compute as pc\n"
        "import pyarrow.parquet as pq\nfrom horizon.zf1 import accumulate, data, lock\n"
    )
    assert prices_problems(allowed) == []
    assert prices_problems("from horizon.zf1 import data") == []
    assert prices_problems("from horizon.zf1.lock import AnchorError") == []


def test_the_prices_rule_rejects_every_other_module_of_the_package() -> None:
    for refused in ("fields", "run_study", F1FACTS):
        assert prices_problems(f"from horizon.zf1 import {refused}"), refused
    assert prices_problems("import horizon.zf1")
    assert prices_problems("from horizon.zf1.sub.deep import x")


def test_the_prices_rule_rejects_what_it_names_from_outside() -> None:
    for refused in ("import pandas", "import scipy.stats", "import requests", "from pandas import read_parquet"):
        assert prices_problems(refused), refused
    for module in ("dataset", "ipc", "feather", "csv", "fs", "orc"):
        assert prices_problems(f"import pyarrow.{module}"), module
        assert prices_problems(f"from pyarrow import {module}"), module
    assert prices_problems("from pyarrow import Table")
    # a from-import of an allowed name is refused too: only the three plain import statements are allowed
    assert prices_problems("from pyarrow import compute as pc")
    assert prices_problems("from pyarrow import parquet as pq")
    assert prices_problems("from pyarrow.parquet import ParquetFile")
    assert prices_problems("def late():\n    import pyarrow.dataset as ds\n    return ds\n")
    # numpy may be taken from in either form
    assert prices_problems("from numpy import asarray") == []


def test_the_f1facts_rule_accepts_the_standard_library_alone() -> None:
    assert f1facts_problems("import argparse\nimport datetime\nfrom typing import Any\nimport os.path\n") == []


def test_the_f1facts_rule_rejects_what_it_names() -> None:
    for refused in ("import numpy", "import pyarrow.compute as pc", "import pandas", "import requests"):
        assert f1facts_problems(refused), refused
    for source in (
        "from horizon.zf1 import data",
        "import horizon.zf1.lock",
        "from horizon.zf1.data import DataError",
        "from horizon.f1 import lock",
        "import horizon.f1.lock",
        "from horizon import f1",
        "def late():\n    from horizon.zf1 import lock\n",
    ):
        assert f1facts_problems(source), source


def test_the_importer_rule_names_every_module_that_imports_f1facts_but_the_allowed_one() -> None:
    forms = (
        "from horizon.zf1 import f1facts",
        "import horizon.zf1.f1facts",
        "from horizon.zf1.f1facts import main",
        "from . import f1facts",
        "from .f1facts import main",
        "def late():\n    from horizon.zf1 import f1facts\n",
    )
    for source in forms:
        graph = {"fields": zf1_edges(imported(source), MODULES), "run_study": zf1_edges(imported(source), MODULES)}
        assert graph["fields"] == {F1FACTS}, source
        assert f1facts_importers(graph) == ["fields"], source
    assert f1facts_importers({"run_study": {F1FACTS}, "f1facts": set(), "data": {"lock"}}) == []


def test_the_importer_self_test_would_be_vacuous_without_f1facts_among_the_modules() -> None:
    # `from horizon.zf1 import f1facts` is mapped to the package itself when the modules set lacks `f1facts`, so a
    # self-test that passes such a set could never see an importer. The self-tests above pass a set that holds it.
    source = "from horizon.zf1 import f1facts"
    assert zf1_edges(imported(source), MODULES - {F1FACTS}) == {INIT}
    assert zf1_edges(imported(source), MODULES) == {F1FACTS}
