"""The import rules of horizon.zf1, checked on the syntax trees of its files (no module is imported).

RULES (brief zf1-03 Part A0)
- Nothing outside `horizon.zf1` is imported except the standard library, numpy, pandas, scipy and pyarrow.
- `data.py`, `checks.py`, `spread.py` and `fields.py` import no module of `horizon.zf1` other than `data`, `checks` and
  `fields`.
- `fields.py` imports only the standard library, numpy and `horizon.zf1.data`.
- The graph of `horizon.zf1` imports has no cycle.

RULES (brief zf1-03 Part B)
- `lock.py` imports, of `horizon.zf1`, only `spread`.
- `estimate.py` imports, of `horizon.zf1`, only `lock`, and from outside only the standard library, numpy and scipy.
- `data.py`, `checks.py`, `spread.py` and `fields.py` import neither `lock` nor `estimate`, directly.
- `estimate.py` holds no number but 0, 1, 2, 0.0, 0.5, 1.0 and 2.0 as a literal.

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
    if name in GUARDED and edges & PART_B:
        out.append(f"{name} imports {sorted(edges & PART_B)} of horizon.zf1")
    if name == "lock" and edges - {"spread"}:
        out.append(f"lock imports {sorted(edges - {'spread'})} of horizon.zf1")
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


def test_lock_reaches_spread_and_nothing_else_of_the_package() -> None:
    edges, _ = package_graph()
    assert edges["lock"] == {"spread"}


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

MODULES = {"data", "checks", "fields", "spread", "run", "lock", "estimate", INIT}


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
    assert rule_violations("lock", {"spread", "data"}, set())
    assert rule_violations("lock", {"estimate"}, set())
    assert rule_violations("estimate", {"lock"}, {"math", "numpy", "scipy"}) == []
    assert rule_violations("estimate", {"lock", "spread"}, {"numpy"})
    assert rule_violations("estimate", {"lock"}, {"pandas"})
    assert rule_violations("estimate", {"lock"}, {"pyarrow"})


def test_a_cycle_is_found_and_a_chain_is_not() -> None:
    assert find_cycle({"a": {"b"}, "b": {"c"}, "c": {"a"}}) == ["a", "b", "c", "a"]
    assert find_cycle({"a": {"a"}}) == ["a", "a"]
    assert find_cycle({"a": {"b", "c"}, "b": {"c"}, "c": set()}) is None
