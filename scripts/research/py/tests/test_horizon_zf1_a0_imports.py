"""The import rules of horizon.zf1, checked on the syntax trees of its files (no module is imported).

RULES (brief zf1-03 Part A0)
- Nothing outside `horizon.zf1` is imported except the standard library, numpy, pandas, scipy and pyarrow.
- `data.py`, `checks.py`, `spread.py` and `fields.py` import no module of `horizon.zf1` other than `data`, `checks` and
  `fields`.
- `fields.py` imports only the standard library, numpy and `horizon.zf1.data`.
- The graph of `horizon.zf1` imports has no cycle.

RULES (brief zf1-03 Part B)
- `lock.py` imports, of `horizon.zf1`, only `spread` and `data`.
- `estimate.py` imports, of `horizon.zf1`, only `lock`, and from outside only the standard library, numpy and scipy.
- `data.py`, `checks.py`, `spread.py` and `fields.py` import neither `lock` nor `estimate`, directly.
- `estimate.py` holds no number but 0, 1, 2, 0.0, 0.5, 1.0 and 2.0 as a literal.

RULES (brief zf1-03 Part A1a)
- `skeleton.py` imports, of `horizon.zf1`, only `data`, `fields`, `checks`, `spread` and `lock`, and from outside only
  the standard library, numpy and pyarrow (so `pyarrow.compute` is allowed). It never imports `pyarrow.parquet`,
  `pyarrow.dataset` or pandas, in any form: that rule needs the full dotted names, which `outside_names` cuts to the
  top-level package, so `outside_dotted` keeps them (`from pyarrow import parquet` is `pyarrow.parquet`).
- `data.py`, `checks.py`, `spread.py` and `fields.py` import none of `lock`, `estimate` and `skeleton`, directly.

RULES (brief zf1-03 Part A1b)
- `accumulate.py` imports, of `horizon.zf1`, only `fields`, `lock`, `skeleton` and `estimate`, and from outside only
  the standard library and numpy (no pyarrow, pandas or scipy, and so no `data`, `checks`, `spread` or `prices`).
- `data.py`, `checks.py`, `spread.py` and `fields.py` import none of `lock`, `estimate`, `skeleton` and `accumulate`,
  directly. `skeleton.py`, `lock.py` and `estimate.py` are kept from `accumulate` by their own allow-sets.

RULES (brief zf1-03 Part C)
- `dryrun.py` imports, of `horizon.zf1`, only `accumulate`, `density`, `estimate`, `fields`, `lock`, `skeleton` and
  `spread`, and from outside only the standard library and numpy (no pyarrow, pandas or scipy).
- `run_pattern.py` imports, of `horizon.zf1`, only `checks`, `data`, `density`, `dryrun`, `fields`, `lock` and
  `skeleton`, and from outside only the standard library.
- The graph still has no cycle (`run` imports `run_pattern`, which imports `dryrun`, which imports none of them).

WHAT IS COUNTED: every `import` and `from ... import` statement of every `horizon/zf1/*.py` file, those inside
functions included. `import horizon.zf1.X` and `from horizon.zf1.X import ...` are an edge to `X`. `from horizon.zf1
import X` is an edge to `X` when `X.py` exists, else an edge to the package `__init__`. Relative imports are resolved
to the same absolute names first.

WHAT IS NOT SEEN: nested subpackages (an import of `horizon.zf1.sub.mod` reads as an edge to `__init__`) and imports
made by `importlib` or `__import__` with a string.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Mapping
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "horizon" / "zf1"
ROOT = ["horizon", "zf1"]
INIT = "__init__"
THIRD_PARTY = {"numpy", "pandas", "scipy", "pyarrow"}
STDLIB = set(sys.stdlib_module_names)
CORE = {"data", "checks", "fields"}
GUARDED = ("data", "checks", "spread", "fields")
PART_B = {"lock", "estimate"}
# The modules that the guarded modules never import: Part B's two, Part A1a's skeleton and Part A1b's accumulator.
LATER = PART_B | {"skeleton", "accumulate"}
SKELETON_EDGES = {"data", "fields", "checks", "spread", "lock"}
SKELETON_OUTSIDE = {"numpy", "pyarrow"}
ACCUMULATE_EDGES = {"fields", "lock", "skeleton", "estimate"}
ACCUMULATE_OUTSIDE = {"numpy"}
DRYRUN_EDGES = {"accumulate", "density", "estimate", "fields", "lock", "skeleton", "spread"}
DRYRUN_OUTSIDE = {"numpy"}
RUN_PATTERN_EDGES = {"checks", "data", "density", "dryrun", "fields", "lock", "skeleton"}
RUN_PATTERN_OUTSIDE: set[str] = set()
# The readers of Parquet files: only `data.py` (and a later `prices.py`) may reach them.
BANNED_READERS = ("pyarrow.parquet", "pyarrow.dataset", "pandas")
# The brief lets the skeleton take only these two names from pyarrow: any other module of it (ipc, feather, csv, fs,
# ...) is a way to read or write a file.
SKELETON_PYARROW = {"pyarrow", "pyarrow.compute"}
# 0.0, 1.0 and 2.0 equal 0, 1 and 2 as set members (and `bool` counts as an int), so four members name all seven values.
PERMITTED_NUMBERS = {0, 1, 2, 0.5}


def imported(source: str) -> list[tuple[str, tuple[str, ...]]]:
    """(absolute module name, names imported from it) for every import statement of a source text."""
    found: list[tuple[str, tuple[str, ...]]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.extend((alias.name, ()) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = ROOT[: max(len(ROOT) - (node.level - 1), 0)]
                module = ".".join([*base, *([node.module] if node.module else [])])
            else:
                module = node.module or ""
            found.append((module, tuple(alias.name for alias in node.names)))
    return found


def zf1_edges(found: list[tuple[str, tuple[str, ...]]], modules: set[str]) -> set[str]:
    """The modules of `horizon.zf1` that the statements import (`INIT` for the package itself)."""
    edges: set[str] = set()
    for module, names in found:
        parts = module.split(".")
        if parts[:2] != ROOT:
            continue
        if len(parts) > 2:
            edges.add(parts[2] if parts[2] in modules else INIT)
        elif names:
            edges.update(name if name in modules else INIT for name in names)
        else:
            edges.add(INIT)
    return edges


def outside_names(found: list[tuple[str, tuple[str, ...]]]) -> set[str]:
    """The top-level names imported from outside `horizon.zf1` (a `horizon.f1` import counts as `horizon`)."""
    return {module.split(".")[0] for module, _names in found if module.split(".")[:2] != ROOT}


def outside_dotted(found: list[tuple[str, tuple[str, ...]]]) -> set[str]:
    """The full dotted names imported from outside `horizon.zf1`: every module, and for a `from` statement every
    `module.name` too (so `from pyarrow import parquet` gives `pyarrow` and `pyarrow.parquet`)."""
    out: set[str] = set()
    for module, names in found:
        if module.split(".")[:2] == ROOT:
            continue
        out.add(module)
        out.update(f"{module}.{name}" for name in names)
    return out


def dotted_violations(name: str, dotted: set[str]) -> list[str]:
    """The dotted names that `skeleton` may not import: a Parquet or dataset reader, or pandas, in any form, and any
    name of pyarrow other than `pyarrow` and `pyarrow.compute`."""
    if name != "skeleton":
        return []
    return [
        f"skeleton imports {d}"
        for d in sorted(dotted)
        if any(d == banned or d.startswith(f"{banned}.") for banned in BANNED_READERS)
        or ((d == "pyarrow" or d.startswith("pyarrow.")) and d not in SKELETON_PYARROW)
    ]


def find_cycle(graph: Mapping[str, set[str]]) -> list[str] | None:
    """A cycle of the graph as a list of nodes, or None."""
    done: set[str] = set()

    def visit(node: str, path: list[str]) -> list[str] | None:
        if node in path:
            return [*path[path.index(node) :], node]
        if node in done:
            return None
        for nxt in sorted(graph.get(node, set())):
            cycle = visit(nxt, [*path, node])
            if cycle:
                return cycle
        done.add(node)
        return None

    for start in sorted(graph):
        cycle = visit(start, [])
        if cycle:
            return cycle
    return None


def rule_violations(name: str, edges: set[str], outside: set[str]) -> list[str]:
    """The rules of this file's docstring for one module, as texts."""
    out: list[str] = []
    if outside - STDLIB - THIRD_PARTY:
        out.append(f"{name} imports {sorted(outside - STDLIB - THIRD_PARTY)} from outside")
    if name in GUARDED and edges - CORE:
        out.append(f"{name} imports {sorted(edges - CORE)} of horizon.zf1")
    if name == "fields":
        if edges - {"data"}:
            out.append(f"fields imports {sorted(edges - {'data'})} of horizon.zf1")
        if outside - STDLIB - {"numpy"}:
            out.append(f"fields imports {sorted(outside - STDLIB - {'numpy'})} from outside")
    if name in GUARDED and edges & LATER:
        out.append(f"{name} imports {sorted(edges & LATER)} of horizon.zf1")
    if name == "lock" and edges - {"spread", "data"}:
        out.append(f"lock imports {sorted(edges - {'spread', 'data'})} of horizon.zf1")
    if name == "skeleton":
        if edges - SKELETON_EDGES:
            out.append(f"skeleton imports {sorted(edges - SKELETON_EDGES)} of horizon.zf1")
        if outside - STDLIB - SKELETON_OUTSIDE:
            out.append(f"skeleton imports {sorted(outside - STDLIB - SKELETON_OUTSIDE)} from outside")
    if name == "accumulate":
        if edges - ACCUMULATE_EDGES:
            out.append(f"accumulate imports {sorted(edges - ACCUMULATE_EDGES)} of horizon.zf1")
        if outside - STDLIB - ACCUMULATE_OUTSIDE:
            out.append(f"accumulate imports {sorted(outside - STDLIB - ACCUMULATE_OUTSIDE)} from outside")
    if name == "dryrun":
        if edges - DRYRUN_EDGES:
            out.append(f"dryrun imports {sorted(edges - DRYRUN_EDGES)} of horizon.zf1")
        if outside - STDLIB - DRYRUN_OUTSIDE:
            out.append(f"dryrun imports {sorted(outside - STDLIB - DRYRUN_OUTSIDE)} from outside")
    if name == "run_pattern":
        if edges - RUN_PATTERN_EDGES:
            out.append(f"run_pattern imports {sorted(edges - RUN_PATTERN_EDGES)} of horizon.zf1")
        if outside - STDLIB - RUN_PATTERN_OUTSIDE:
            out.append(f"run_pattern imports {sorted(outside - STDLIB - RUN_PATTERN_OUTSIDE)} from outside")
    if name == "estimate":
        if edges - {"lock"}:
            out.append(f"estimate imports {sorted(edges - {'lock'})} of horizon.zf1")
        if outside - STDLIB - {"numpy", "scipy"}:
            out.append(f"estimate imports {sorted(outside - STDLIB - {'numpy', 'scipy'})} from outside")
    return out


def package_graph() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    files = sorted(PACKAGE_DIR.glob("*.py"))
    modules = {p.stem for p in files}
    edges: dict[str, set[str]] = {}
    outside: dict[str, set[str]] = {}
    for path in files:
        found = imported(path.read_text(encoding="utf-8"))
        edges[path.stem] = zf1_edges(found, modules)
        outside[path.stem] = outside_names(found)
    return edges, outside


def package_dotted() -> dict[str, set[str]]:
    """The full dotted names each module of the package imports from outside it."""
    return {
        path.stem: outside_dotted(imported(path.read_text(encoding="utf-8")))
        for path in sorted(PACKAGE_DIR.glob("*.py"))
    }


# ---------------------------------------------------------------- the real package


def test_the_package_obeys_the_import_rules() -> None:
    edges, outside = package_graph()
    assert {"data", "checks", "fields", "spread", "run", "lock", "estimate", INIT} <= set(edges)
    for name in sorted(edges):
        assert rule_violations(name, edges[name], outside[name]) == [], name


def test_the_graph_of_horizon_zf1_imports_has_no_cycle() -> None:
    edges, _ = package_graph()
    assert find_cycle(edges) is None


def test_fields_reaches_data_and_nothing_else_of_the_package() -> None:
    edges, outside = package_graph()
    assert edges["fields"] == {"data"}
    assert outside["fields"] <= STDLIB | {"numpy"}
    assert "checks" in edges["run"] and "fields" in edges["checks"] and "data" in edges["checks"]


# ---------------------------------------------------------------- Part B: lock and estimate


def test_lock_reaches_spread_and_data_and_nothing_else_of_the_package() -> None:
    edges, _ = package_graph()
    assert edges["lock"] == {"spread", "data"}


def test_estimate_reaches_lock_and_nothing_else_of_the_package() -> None:
    edges, _ = package_graph()
    assert edges["estimate"] == {"lock"}


def test_estimate_imports_only_the_standard_library_numpy_and_scipy_from_outside() -> None:
    _, outside = package_graph()
    assert outside["estimate"] <= STDLIB | {"numpy", "scipy"}
    assert {"numpy", "scipy"} <= outside["estimate"]


def test_the_stage_a_modules_import_neither_lock_nor_estimate() -> None:
    edges, _ = package_graph()
    for name in GUARDED:
        assert not edges[name] & PART_B, name


# ---------------------------------------------------------------- Part A1a: skeleton


def test_the_guarded_modules_import_none_of_lock_estimate_and_skeleton() -> None:
    edges, _ = package_graph()
    assert "skeleton" in edges
    for name in GUARDED:
        assert not edges[name] & LATER, name
        assert edges[name] <= CORE, name


def test_skeleton_reaches_only_data_fields_checks_spread_and_lock_of_the_package() -> None:
    edges, _ = package_graph()
    assert edges["skeleton"] <= SKELETON_EDGES
    assert {"data", "lock"} <= edges["skeleton"]
    assert not edges["skeleton"] & {"estimate", "run", "prices", INIT}


def test_skeleton_imports_only_the_standard_library_numpy_and_pyarrow_from_outside() -> None:
    _, outside = package_graph()
    assert outside["skeleton"] <= STDLIB | SKELETON_OUTSIDE
    assert {"numpy", "pyarrow"} <= outside["skeleton"]


def test_skeleton_imports_no_parquet_reader_dataset_or_pandas_in_any_form() -> None:
    dotted = package_dotted()
    assert "pyarrow.compute" in dotted["skeleton"]
    assert dotted_violations("skeleton", dotted["skeleton"]) == []
    assert not {d for d in dotted["skeleton"] if d.split(".")[0] == "pandas"}


def test_skeleton_takes_only_pyarrow_and_pyarrow_compute_from_pyarrow() -> None:
    dotted = package_dotted()["skeleton"]
    from_pyarrow = {d for d in dotted if d == "pyarrow" or d.startswith("pyarrow.")}
    assert from_pyarrow <= SKELETON_PYARROW
    assert from_pyarrow == {"pyarrow", "pyarrow.compute"}


def test_the_pyarrow_allow_list_refuses_every_other_module_of_pyarrow() -> None:
    def violations(source: str) -> list[str]:
        return dotted_violations("skeleton", outside_dotted(imported(source)))

    assert violations("import pyarrow as pa\nimport pyarrow.compute as pc\n") == []
    assert violations("from pyarrow import compute as pc\n") == []
    for module in ("ipc", "feather", "csv", "fs", "json", "orc", "flight", "substrait"):
        assert violations(f"import pyarrow.{module}") == [f"skeleton imports pyarrow.{module}"], module
        assert violations(f"import pyarrow.{module} as m") == [f"skeleton imports pyarrow.{module}"], module
        assert violations(f"from pyarrow import {module}") == [f"skeleton imports pyarrow.{module}"], module
        # this form names the module and the name taken from it
        assert violations(f"from pyarrow.{module} import something") == [
            f"skeleton imports pyarrow.{module}",
            f"skeleton imports pyarrow.{module}.something",
        ], module
    # a name taken straight from pyarrow is refused too: only the module and its compute submodule are allowed
    assert violations("from pyarrow import Table") == ["skeleton imports pyarrow.Table"]
    # the rule is the skeleton's only
    assert dotted_violations("data", outside_dotted(imported("import pyarrow.ipc"))) == []


# ---------------------------------------------------------------- Part A1b: accumulate


def test_accumulate_reaches_only_fields_lock_skeleton_and_estimate_of_the_package() -> None:
    edges, _ = package_graph()
    assert edges["accumulate"] <= ACCUMULATE_EDGES
    assert ACCUMULATE_EDGES == edges["accumulate"]
    assert not edges["accumulate"] & {"data", "checks", "spread", "run", "prices", INIT}


def test_accumulate_imports_only_the_standard_library_and_numpy_from_outside() -> None:
    _, outside = package_graph()
    assert outside["accumulate"] <= STDLIB | ACCUMULATE_OUTSIDE
    assert "numpy" in outside["accumulate"]
    dotted = package_dotted()["accumulate"]
    assert not {d for d in dotted if d.split(".")[0] in {"pyarrow", "pandas", "scipy"}}


def test_the_accumulate_rules_reject_what_they_name() -> None:
    allowed = {"fields", "lock", "skeleton", "estimate"}
    assert rule_violations("accumulate", allowed, {"numpy", "dataclasses", "datetime", "math"}) == []
    assert rule_violations("accumulate", {"fields", "lock"}, set()) == []
    for refused in ("data", "checks", "spread", "run", "prices", INIT):
        assert rule_violations("accumulate", {*allowed, refused}, {"numpy"}), refused
    for refused in ("pyarrow", "scipy", "pandas", "requests"):
        assert rule_violations("accumulate", allowed, {"numpy", refused}), refused
    # no other module is held to the accumulator's rules, and the guarded modules may not reach it
    assert rule_violations("run", {"checks", "accumulate"}, {"pandas"}) == []
    for name in GUARDED:
        assert rule_violations(name, {"data", "accumulate"}, set()), name
    # the three modules below it are kept from it by their own allow-sets
    assert rule_violations("skeleton", {"data", "accumulate"}, set())
    assert rule_violations("lock", {"spread", "accumulate"}, set())
    assert rule_violations("estimate", {"lock", "accumulate"}, {"numpy"})


# ---------------------------------------------------------------- Part C: dryrun and run_pattern


def test_dryrun_reaches_only_its_seven_modules_of_the_package_and_numpy_from_outside() -> None:
    edges, outside = package_graph()
    assert edges["dryrun"] <= DRYRUN_EDGES
    assert {"accumulate", "density", "lock", "skeleton", "spread"} <= edges["dryrun"]
    assert not edges["dryrun"] & {"data", "checks", "run", "run_pattern", INIT}
    assert outside["dryrun"] <= STDLIB | DRYRUN_OUTSIDE
    assert "numpy" in outside["dryrun"]
    dotted = package_dotted()["dryrun"]
    assert not {d for d in dotted if d.split(".")[0] in {"pyarrow", "pandas", "scipy"}}


def test_run_pattern_reaches_only_its_seven_modules_of_the_package_and_the_standard_library() -> None:
    edges, outside = package_graph()
    assert edges["run_pattern"] <= RUN_PATTERN_EDGES
    assert {"checks", "data", "density", "dryrun", "skeleton"} <= edges["run_pattern"]
    assert not edges["run_pattern"] & {"accumulate", "estimate", "spread", "run", INIT}
    assert outside["run_pattern"] <= STDLIB


def test_run_reaches_run_pattern_and_no_other_module_does() -> None:
    edges, _ = package_graph()
    assert "run_pattern" in edges["run"]
    assert sorted(name for name, targets in edges.items() if "run_pattern" in targets) == ["run"]
    assert sorted(name for name, targets in edges.items() if "dryrun" in targets) == ["run_pattern"]


def test_the_part_c_rules_reject_what_they_name() -> None:
    assert rule_violations("dryrun", set(DRYRUN_EDGES), {"numpy", "json", "queue", "threading"}) == []
    assert rule_violations("dryrun", {"lock"}, set()) == []
    for refused in ("data", "checks", "run", "run_pattern", INIT):
        assert rule_violations("dryrun", {*DRYRUN_EDGES, refused}, {"numpy"}), refused
    for refused in ("pyarrow", "pandas", "scipy", "requests"):
        assert rule_violations("dryrun", set(DRYRUN_EDGES), {"numpy", refused}), refused
    assert rule_violations("run_pattern", set(RUN_PATTERN_EDGES), {"json", "multiprocessing", "resource"}) == []
    for refused in ("accumulate", "estimate", "spread", "run", INIT):
        assert rule_violations("run_pattern", {*RUN_PATTERN_EDGES, refused}, set()), refused
    for refused in ("numpy", "pyarrow", "pandas", "scipy"):
        assert rule_violations("run_pattern", set(RUN_PATTERN_EDGES), {refused}), refused
    # no other module is held to these two allow-sets
    assert rule_violations("run", {"run_pattern", "dryrun"}, set()) == []


def test_lock_imports_only_the_standard_library_from_outside() -> None:
    _, outside = package_graph()
    assert outside["lock"] <= STDLIB


def test_estimate_holds_no_number_of_its_own() -> None:
    tree = ast.parse((PACKAGE_DIR / "estimate.py").read_text(encoding="utf-8"))
    numbers = [
        node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, int | float)
    ]
    assert numbers, "the literal test must see some numbers"
    assert [value for value in numbers if value not in PERMITTED_NUMBERS] == []


def test_the_literal_test_rejects_what_it_names() -> None:
    for source, bad in (("x = 10", True), ("x = 0.05", True), ("x = -1", False), ("x = 2.0 + 0.5 + True", False)):
        found = [
            node.value
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Constant) and isinstance(node.value, int | float)
        ]
        assert bool([v for v in found if v not in PERMITTED_NUMBERS]) is bad, source


# ---------------------------------------------------------------- the analysis itself, on small texts

MODULES = {"data", "checks", "fields", "spread", "run", "lock", "estimate", "skeleton", "accumulate", INIT}


def edges_of(source: str) -> set[str]:
    return zf1_edges(imported(source), MODULES)


def test_import_forms_are_resolved_to_edges() -> None:
    assert edges_of("import horizon.zf1.data") == {"data"}
    assert edges_of("import horizon.zf1.data as d") == {"data"}
    assert edges_of("from horizon.zf1.data import DataError") == {"data"}
    assert edges_of("from horizon.zf1 import data, fields") == {"data", "fields"}
    assert edges_of("from horizon.zf1 import STUDY") == {INIT}
    assert edges_of("import horizon.zf1") == {INIT}
    assert edges_of("from horizon.zf1.sub.deep import x") == {INIT}
    assert edges_of("from . import data") == {"data"}
    assert edges_of("from .fields import fee_class") == {"fields"}
    assert edges_of("import numpy as np\nimport json") == set()


def test_an_import_inside_a_function_counts() -> None:
    source = "def late():\n    from horizon.zf1 import checks\n    import pandas\n    return checks, pandas\n"
    found = imported(source)
    assert zf1_edges(found, MODULES) == {"checks"}
    assert outside_names(found) == {"pandas"}


def test_outside_names_name_the_top_level_package() -> None:
    found = imported("import numpy.linalg\nfrom scipy import stats\nfrom horizon.f1 import lock\nfrom .. import f1\n")
    assert outside_names(found) == {"numpy", "scipy", "horizon"}
    assert outside_names(imported("from . import data\nimport horizon.zf1.fields")) == set()


def test_the_rules_reject_what_they_name() -> None:
    assert rule_violations("data", set(), {"json", "numpy", "pyarrow"}) == []
    assert rule_violations("data", {"run"}, set())
    assert rule_violations("spread", {"data", "run"}, set())
    assert rule_violations("checks", {"data", "fields"}, {"pandas"}) == []
    assert rule_violations("checks", {"data"}, {"requests"})
    assert rule_violations("fields", {"data"}, {"json", "numpy"}) == []
    assert rule_violations("fields", {"data", "checks"}, set())
    assert rule_violations("fields", {"data"}, {"pandas"})
    assert rule_violations("run", {"checks", "data", "fields", "spread"}, set()) == []
    assert rule_violations("run", {"checks", "lock", "estimate"}, set()) == []
    assert rule_violations("data", {"lock"}, set())
    assert rule_violations("checks", {"data", "estimate"}, set())
    assert rule_violations("fields", {"data", "lock"}, set())
    assert rule_violations("spread", {"data", "lock"}, set())
    assert rule_violations("lock", {"spread"}, {"fractions"}) == []
    assert rule_violations("lock", {"spread", "data"}, set()) == []
    assert rule_violations("lock", {"estimate"}, set())
    assert rule_violations("estimate", {"lock"}, {"math", "numpy", "scipy"}) == []
    assert rule_violations("estimate", {"lock", "spread"}, {"numpy"})
    assert rule_violations("estimate", {"lock"}, {"pandas"})
    assert rule_violations("estimate", {"lock"}, {"pyarrow"})


def test_the_skeleton_rules_reject_what_they_name() -> None:
    allowed = {"data", "fields", "checks", "spread", "lock"}
    assert rule_violations("skeleton", allowed, {"numpy", "pyarrow", "dataclasses", "datetime"}) == []
    assert rule_violations("skeleton", {"data", "lock"}, set()) == []
    assert rule_violations("skeleton", {*allowed, "estimate"}, set())
    assert rule_violations("skeleton", {*allowed, "run"}, set())
    assert rule_violations("skeleton", {*allowed, "prices"}, set())
    assert rule_violations("skeleton", allowed, {"scipy"})
    assert rule_violations("skeleton", allowed, {"pandas"})
    assert rule_violations("skeleton", allowed, {"requests"})
    # the guarded modules may not reach the skeleton, and the other modules are not held to the skeleton's rule
    for name in GUARDED:
        assert rule_violations(name, {"data", "skeleton"}, set()), name
    assert rule_violations("estimate", {"lock"}, {"numpy"}) == []
    assert rule_violations("run", {"checks", "skeleton"}, {"pandas"}) == []


def test_the_dotted_names_are_kept_and_the_banned_readers_are_found_in_every_form() -> None:
    def violations(source: str) -> list[str]:
        return dotted_violations("skeleton", outside_dotted(imported(source)))

    assert outside_dotted(imported("import pyarrow.compute as pc")) == {"pyarrow.compute"}
    assert outside_dotted(imported("from pyarrow import compute as pc")) == {"pyarrow", "pyarrow.compute"}
    assert outside_dotted(imported("import numpy as np\nfrom horizon.zf1 import data")) == {"numpy"}
    assert violations("import pyarrow as pa\nimport pyarrow.compute as pc\nimport numpy as np\n") == []
    assert violations("from pyarrow import compute\nfrom collections import Counter\n") == []
    for source in (
        "import pyarrow.parquet",
        "import pyarrow.parquet as pq",
        "from pyarrow import parquet",
        "from pyarrow import parquet as pq",
        "from pyarrow.parquet import ParquetFile",
        "import pyarrow.dataset",
        "import pyarrow.dataset as ds",
        "from pyarrow import dataset",
        "from pyarrow.dataset import dataset",
        "import pandas",
        "import pandas as pd",
        "import pandas.io.parquet",
        "from pandas import read_parquet",
        "def late():\n    import pyarrow.parquet as pq\n    return pq\n",
    ):
        assert violations(source), source
    # only the skeleton is held to this rule: data.py reads Parquet
    assert dotted_violations("data", outside_dotted(imported("import pyarrow.parquet as pq"))) == []


def test_a_cycle_is_found_and_a_chain_is_not() -> None:
    assert find_cycle({"a": {"b"}, "b": {"c"}, "c": {"a"}}) == ["a", "b", "c", "a"]
    assert find_cycle({"a": {"a"}}) == ["a", "a"]
    assert find_cycle({"a": {"b", "c"}, "b": {"c"}, "c": set()}) is None
