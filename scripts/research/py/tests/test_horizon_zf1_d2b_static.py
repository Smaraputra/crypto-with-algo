"""Static tests of `run_study.py` (Part D2b): its imports, the names it must not use, and the words of its stages. Every
rule reads the syntax tree or the text of the file.

RULES
- `run_study` imports, of `horizon.zf1`, only the modules that the brief names (it is the one module that imports
  `prices` and `f1facts`, and it does not import `dryrun` or `run_pattern`), and from outside only the standard library
  and numpy.
- It never reads `__context__` or `__cause__` of an error, never calls `AnchorChecked`, never prints, and never names a
  Parquet reader.
- Its stage words are the fixed words of the brief, in order."""

from __future__ import annotations

import ast
from pathlib import Path

from horizon.zf1 import run_study
from tests.test_horizon_zf1_a0_imports import INIT, STDLIB, imported, outside_names, zf1_edges

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "horizon" / "zf1"
STUDY_PATH = PACKAGE_DIR / "run_study.py"
STUDY_EDGES = {
    "accumulate",
    "checks",
    "data",
    "density",
    "estimate",
    "f1facts",
    "fields",
    "lock",
    "prices",
    "report",
    "run",
    "skeleton",
    "spread",
}
STUDY_OUTSIDE = {"numpy"}
FORBIDDEN_EDGES = {"dryrun", "run_pattern", "c_support"}
PARQUET_NAMES = {"pq", "parquet", "dataset", "ParquetFile"}


def modules() -> set[str]:
    return {path.stem for path in PACKAGE_DIR.glob("*.py")}


def tree() -> ast.Module:
    return ast.parse(STUDY_PATH.read_text("utf-8"))


def test_the_study_module_imports_the_modules_of_the_brief_and_nothing_else() -> None:
    found = imported(STUDY_PATH.read_text("utf-8"))
    edges = zf1_edges(found, modules())
    assert INIT not in edges
    assert edges == STUDY_EDGES
    assert not edges & FORBIDDEN_EDGES


def test_the_study_module_imports_only_the_standard_library_and_numpy_from_outside() -> None:
    found = imported(STUDY_PATH.read_text("utf-8"))
    outside = outside_names(found)
    assert outside - STDLIB == STUDY_OUTSIDE
    assert "__future__" in outside


def test_it_never_reads_the_cause_or_the_context_of_an_error() -> None:
    names = {node.attr for node in ast.walk(tree()) if isinstance(node, ast.Attribute)}
    names |= {node.id for node in ast.walk(tree()) if isinstance(node, ast.Name)}
    assert not names & {"__context__", "__cause__", "__traceback__", "format_exc", "print_exc", "format_exception"}


def test_it_never_creates_the_certified_anchor_object_and_never_prints() -> None:
    calls = {
        node.func.id if isinstance(node.func, ast.Name) else node.func.attr
        for node in ast.walk(tree())
        if isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute))
    }
    assert "AnchorChecked" not in calls
    assert "print" not in calls
    assert "copy" not in calls and "deepcopy" not in calls and "pickle" not in calls


def test_it_names_no_parquet_reader() -> None:
    names = {node.attr for node in ast.walk(tree()) if isinstance(node, ast.Attribute)}
    names |= {node.id for node in ast.walk(tree()) if isinstance(node, ast.Name)}
    assert not names & PARQUET_NAMES


def test_the_stage_words_are_those_of_the_brief_in_order() -> None:
    assert run_study.STAGES == (
        "arguments",
        "output",
        "legs",
        "brackets",
        "tree",
        "first run",
        "archive",
        "anchor",
        "sets",
        "parameters",
        "accounts",
        "pass 1",
        "recount",
        "pass 2",
        "judge",
        "views",
        "render",
        "mark",
        "result write",
    )


def test_every_exit_is_one_or_two_and_the_refusals_are_the_first_ten_stages() -> None:
    codes = [run_study.exit_code(stage) for stage in run_study.STAGES]
    assert codes == [2] * 10 + [1] * 9


def test_the_command_is_run_as_a_module_with_a_main_guard() -> None:
    text = STUDY_PATH.read_text("utf-8")
    assert 'if __name__ == "__main__":' in text
    assert "sys.exit(main())" in text
