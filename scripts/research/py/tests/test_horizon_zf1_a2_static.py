"""Static tests of Part A2 (`horizon/zf1/density.py` and the spread reader of `run.py`). Every test reads source files
with `ast` and imports none of the package. Each rule has a self-test on a small source text, so a rule that stopped
seeing its form would fail here before it let a real file through.

WHAT IS CHECKED
- `density.py` imports only the standard library, numpy and the modules `accumulate`, `estimate`, `fields`, `lock` and
  `skeleton` of the package. It imports no `json`, no `pyarrow`, and none of `data`, `checks`, `spread` and `run`.
- `density.py` holds no numeric literal but 0, 1, 2 and 100, and exactly one 5, the value of `C8_TOP_MARKETS`.
- `density.py` holds none of the exact string literals `price`, `size`, `usdc_amount`, `S_kv`, `S_star_kv`, `S_ref` and
  `SHARE`, no Parquet reader, no `open_day_file`, and calls no function that opens, reads or parses a file.
- `read_spread_minutes` is named only in `run.py` and `run_study.py` (Part D2b, the command `run`), and it is one of
  the names the Part A1 spread-record rule bans from `dryrun.py` and `run_pattern.py`.
- `run.py` holds the exact literal `S_kv` once (the null test of the spread reader) and none of `S_star_kv`, `S_ref` and
  `SHARE`, and its docstring quotes the sentence of the text that no step before the run holds both.
"""

from __future__ import annotations

import ast

from tests.test_horizon_zf1_a0_imports import STDLIB, imported, outside_dotted, outside_names, zf1_edges
from tests.test_horizon_zf1_a1_static import (
    PACKAGE_DIR,
    SPREAD_RECORD_NAMES,
    _names_used,
    literal_problems,
    open_day_file_problems,
    reader_problems,
    spread_record_problems,
)

DENSITY_EDGES = {"accumulate", "estimate", "fields", "lock", "skeleton"}
DENSITY_NOT_IMPORTED = {"data", "checks", "spread", "run"}
DENSITY_OUTSIDE = {"numpy"}
PERMITTED_NUMBERS = {0, 1, 2, 100}
TOP_NAME = "C8_TOP_MARKETS"
EXACT_LITERALS = frozenset({"price", "size", "usdc_amount", "S_kv", "S_star_kv", "S_ref", "SHARE"})
FILE_CALLS = frozenset(
    {"open", "Path", "read_text", "read_bytes", "write_text", "write_bytes", "load", "loads", "dump", "dumps"}
)
READER_NAME = "read_spread_minutes"


def module_text(name: str) -> str:
    return (PACKAGE_DIR / f"{name}.py").read_text(encoding="utf-8")


# ---------------------------------------------------------------- the rules, on source text


def number_problems(source: str) -> list[str]:
    """Every numeric literal outside `PERMITTED_NUMBERS`, except the one 5 that is the value of `TOP_NAME`."""
    tree = ast.parse(source)
    allowed: set[int] = set()
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == TOP_NAME for t in node.targets)
            and isinstance(node.value, ast.Constant)
            and node.value.value == 5
            and type(node.value.value) is int
        ):
            allowed.add(id(node.value))
            break
    return [
        f"line {node.lineno}: the number {node.value!r}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, int | float)
        and not isinstance(node.value, bool)
        and node.value not in PERMITTED_NUMBERS
        and id(node) not in allowed
    ]


def exact_literal_problems(source: str, banned: frozenset[str] = EXACT_LITERALS) -> list[str]:
    return [
        f"line {node.lineno}: the literal {node.value!r}"
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in banned
    ]


def file_call_problems(source: str) -> list[str]:
    """A name or attribute that opens, reads, writes or parses a file, called or not."""
    return [f"line {line}: names {name}" for line, name in _names_used(ast.parse(source)) if name in FILE_CALLS]


def package_edges() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    files = sorted(PACKAGE_DIR.glob("*.py"))
    modules = {p.stem for p in files}
    found = {p.stem: imported(p.read_text(encoding="utf-8")) for p in files}
    return (
        {name: zf1_edges(statements, modules) for name, statements in found.items()},
        {name: outside_names(statements) for name, statements in found.items()},
    )


# ---------------------------------------------------------------- density.py: imports


def test_density_reaches_only_the_five_modules_of_the_package_it_may_use() -> None:
    edges, outside = package_edges()
    assert "density" in edges
    assert edges["density"] <= DENSITY_EDGES
    assert not edges["density"] & DENSITY_NOT_IMPORTED
    assert outside["density"] <= STDLIB | DENSITY_OUTSIDE
    assert "numpy" in outside["density"]
    dotted = outside_dotted(imported(module_text("density")))
    assert not {d for d in dotted if d.split(".")[0] in {"json", "pyarrow", "pandas", "scipy"}}


def test_only_run_dryrun_run_pattern_and_run_study_import_density() -> None:
    edges, _ = package_edges()
    assert "density" in edges["run"]
    assert sorted(name for name, targets in edges.items() if "density" in targets) == [
        "dryrun",
        "run",
        "run_pattern",
        "run_study",
    ]


def test_the_import_rule_sees_the_forms_it_names() -> None:
    modules = {"data", "checks", "spread", "run", "accumulate", "density"}

    def edges_of(source: str) -> set[str]:
        return zf1_edges(imported(source), modules)

    assert edges_of("from horizon.zf1 import data") == {"data"}
    assert edges_of("import horizon.zf1.spread as s") == {"spread"}
    assert edges_of("from horizon.zf1.run import main") == {"run"}
    assert outside_names(imported("import json\nimport pyarrow.parquet as pq")) == {"json", "pyarrow"}


# ---------------------------------------------------------------- density.py: numbers


def test_density_holds_no_number_but_zero_one_two_one_hundred_and_the_one_five() -> None:
    source = module_text("density")
    assert number_problems(source) == []
    tops = [
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == TOP_NAME for t in node.targets)
    ]
    assert len(tops) == 1
    assert isinstance(tops[0].value, ast.Constant) and tops[0].value.value == 5


def test_the_number_rule_sees_every_other_number_and_a_second_five() -> None:
    assert number_problems("x = 0\ny = 1\nz = 2\nw = 100\nv = 0.0\nu = -1\n") == []
    assert number_problems("C8_TOP_MARKETS = 5\n") == []
    for source in (
        "x = 5\n",
        "x = 7\n",
        "x = 0.5\n",
        "x = 99\n",
        "C8_TOP_MARKETS = 6\n",
        "C8_TOP_MARKETS = 5\nother = 5\n",
        "C8_TOP_MARKETS = 5.0\n",
        "def f(top=5):\n    return top\n",
        "x = [3, 4]\n",
    ):
        assert number_problems(source), source
    assert number_problems("flag = True\n") == []


# ---------------------------------------------------------------- density.py: literals, readers, files


def test_density_holds_no_banned_literal_no_parquet_reader_and_no_open_day_file() -> None:
    source = module_text("density")
    assert exact_literal_problems(source) == []
    assert literal_problems("density", source) == []
    assert reader_problems(source) == []
    assert open_day_file_problems(source) == []


def test_density_calls_nothing_that_opens_reads_or_parses_a_file() -> None:
    assert file_call_problems(module_text("density")) == []


def test_the_literal_rule_sees_each_banned_literal_in_a_string_position() -> None:
    for literal in sorted(EXACT_LITERALS):
        assert exact_literal_problems(f"x = {literal!r}\n"), literal
        assert exact_literal_problems(f"row[{literal!r}]\n"), literal
        assert exact_literal_problems(f"f(name={literal!r})\n"), literal
    # a longer text that mentions a word is not the literal
    assert exact_literal_problems('x = "the S_kv column"\ny = "S_kv_"\nz = SHARE\n') == []


def test_the_file_rule_sees_a_call_an_attribute_and_a_json_reader() -> None:
    for source in (
        "open(path)\n",
        "Path(p).read_text()\n",
        "p.read_bytes()\n",
        "import json\njson.load(f)\n",
        "import json\njson.loads(s)\n",
        "from pathlib import Path\n",
        "q.write_text(t)\n",
    ):
        assert file_call_problems(source), source
    assert file_call_problems("x = sorted(values)\n") == []


# ---------------------------------------------------------------- the spread reader in run.py


def test_the_spread_reader_is_a_name_the_spread_record_rule_bans_and_only_run_names_it() -> None:
    assert READER_NAME in SPREAD_RECORD_NAMES
    assert spread_record_problems(f"x = {READER_NAME}(path)\n")
    assert spread_record_problems(f"from horizon.zf1.run import {READER_NAME}\n")
    holders = sorted(
        path.stem
        for path in PACKAGE_DIR.glob("*.py")
        if any(name == READER_NAME for _, name in _names_used(ast.parse(path.read_text(encoding="utf-8"))))
    )
    assert holders == ["run", "run_study"]


def test_run_holds_the_exact_literal_s_kv_once_and_no_other_spread_literal() -> None:
    source = module_text("run")
    found = [
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and node.value in EXACT_LITERALS
    ]
    assert found == ["S_kv"]
    assert exact_literal_problems(source, frozenset({"S_star_kv", "S_ref", "SHARE"})) == []
    assert exact_literal_problems(source, frozenset({"price", "size", "usdc_amount"})) == []
    assert literal_problems("run", source) == []


def test_density_and_run_name_no_spread_value_in_any_attribute_or_name() -> None:
    banned = {"S_kv", "S_star_kv", "S_ref", "SHARE"}
    for module in ("density", "run"):
        names = {name for _, name in _names_used(ast.parse(module_text(module)))}
        assert not names & banned, module


def test_the_docstring_of_run_states_that_no_step_before_the_run_holds_both() -> None:
    doc = ast.get_docstring(ast.parse(module_text("run")))
    assert doc is not None
    flat = " ".join(doc.split())  # the sentence is wrapped over two lines of the docstring
    assert "No step before the run holds both" in flat
    assert "THE SPREAD RECORD IS READ ONCE AND RELEASED" in flat


def test_the_docstring_of_density_states_that_it_reads_no_file() -> None:
    doc = ast.get_docstring(ast.parse(module_text("density")))
    assert doc is not None
    assert "reads no file and opens no path" in " ".join(doc.split())
