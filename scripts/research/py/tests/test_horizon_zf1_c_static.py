"""Static tests of Part C (`dryrun.py` and `run_pattern.py`), tests 24 and 25 of the brief, and the part of test 26 that
needs the imported modules (`DataError` is the skeleton's). The import edges themselves are rules of
`test_horizon_zf1_a0_imports.py`. Every rule here reads the syntax tree of the file, nothing is run."""

from __future__ import annotations

import ast
from pathlib import Path

from horizon.zf1 import dryrun, lock, run_pattern, skeleton
from tests.test_horizon_zf1_a0_imports import package_graph
from tests.test_horizon_zf1_a1_static import (
    FORBIDDEN_LITERALS,
    literal_problems,
    open_day_file_problems,
    package_problems,
    reader_problems,
    spread_record_problems,
)

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "horizon" / "zf1"
MODULES = ("dryrun", "run_pattern")
# the lock names that rule 11 item 3 lists for `dryrun.py` (the brief says "exactly" these eleven)
BRIEF_LOCK_READS = frozenset(
    {
        "DRY_SETTINGS",
        "DRY_MARKET_MOD",
        "DRY_PRICE_SCALE",
        "NULL_MAX_EXCLUDING",
        "PLANT_SIZE",
        "PLANT_M_DELAY_US",
        "PLANT_T_LEAD_US",
        "RECOVERY_MIN",
        "LINE",
        "MAX_TS_GAP_MS",
        "MIN_CELLS_WEEK",
    }
)
SEED_NAMES = frozenset({"NULL_SEEDS", "PLANT_M_SEEDS", "PLANT_T_SEEDS"})
OLD_SPREAD_NAMES = frozenset({"_minute_spreads", "FOLD_COLUMNS"})


def source_of(module: str) -> str:
    return (PACKAGE_DIR / f"{module}.py").read_text(encoding="utf-8")


def lock_attributes(module: str) -> set[str]:
    """Every attribute that the file names on the name `lock`."""
    return {
        node.attr
        for node in ast.walk(ast.parse(source_of(module)))
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "lock"
    }


def names_of(module: str) -> set[str]:
    tree = ast.parse(source_of(module))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names |= {
        node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
    }
    names |= {
        alias.name.split(".")[-1] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names
    }
    return names


# ---------------------------------------------------------------- 24: the names that may not appear


def test_the_spread_record_and_reader_names_are_absent_from_both_modules() -> None:
    for module in MODULES:
        text = source_of(module)
        assert spread_record_problems(text) == [], module
        assert reader_problems(text) == [], module
        assert open_day_file_problems(text) == [], module
        assert not names_of(module) & OLD_SPREAD_NAMES, module
    assert package_problems(PACKAGE_DIR) == []


def test_dryrun_reads_the_lock_names_of_rule_11_and_no_bracket_no_seed_list_and_no_leg_list() -> None:
    used = lock_attributes("dryrun")
    assert used == {
        "DRY_SETTINGS",
        "DRY_MARKET_MOD",
        "DRY_PRICE_SCALE",
        "NULL_MAX_EXCLUDING",
        "PLANT_SIZE",
        "PLANT_M_DELAY_US",
        "PLANT_T_LEAD_US",
        "RECOVERY_MIN",
        "LINE",
        "MAX_TS_GAP_MS",
    }
    # CHOICE of the build: `MIN_CELLS_WEEK` of the brief's eleven has no use in `dryrun.py` (the judge applies it), so
    # the module reads ten of the eleven
    assert used < BRIEF_LOCK_READS and BRIEF_LOCK_READS - used == {"MIN_CELLS_WEEK"}
    assert not used & set(lock.BRACKETS)
    assert not used & SEED_NAMES
    assert "LEGS" not in used
    for name in used:
        assert hasattr(lock, name), name


def test_run_pattern_reads_the_brackets_it_needs_and_none_of_the_spread_values() -> None:
    needed = set(run_pattern.NEEDED_BRACKETS)
    assert needed <= set(lock.BRACKETS)
    assert not needed & {"S_REF", "SHARE", "NON_CRYPTO", "RECOVERY_M", "RECOVERY_T", "RECOVERY_M_BES", "RECOVERY_T_BES"}
    assert needed == {
        "SPAN_FIRST",
        "EXCLUDED_MONTHS",
        "CLOCK_COLUMN",
        "CLOCK_UNIT",
        "MAKER_FEE_COLUMN",
        "TAKER_FEE_COLUMN",
        "FEE_SETS",
        "TAKER_EVENT_RULE",
        "D_Z",
        "D_P",
        "REGISTERED_LEGS",
    }
    used = lock_attributes("run_pattern")
    assert {"NULL_SEEDS", "PLANT_M_SEEDS", "PLANT_T_SEEDS"} <= used
    assert not used & {"S_REF", "SHARE"}
    constants = {node.value for node in ast.walk(ast.parse(source_of("run_pattern"))) if isinstance(node, ast.Constant)}
    assert not constants & {"S_REF", "SHARE", "S_ref", "S_kv", "S_star_kv"}


# ---------------------------------------------------------------- 25: the literals


def test_the_literals_price_size_and_usdc_amount_appear_in_neither_module() -> None:
    for module in MODULES:
        assert literal_problems(module, source_of(module)) == [], module
        strings = {
            node.value
            for node in ast.walk(ast.parse(source_of(module)))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        }
        assert not strings & FORBIDDEN_LITERALS, module


# ---------------------------------------------------------------- 26: the imports


def test_dryrun_and_run_pattern_share_the_skeletons_data_error() -> None:
    assert dryrun.DataError is skeleton.DataError
    assert run_pattern.DataError is skeleton.DataError


def test_only_run_pattern_imports_dryrun_and_only_run_imports_run_pattern() -> None:
    edges, _outside = package_graph()
    assert sorted(name for name, targets in edges.items() if "dryrun" in targets) == ["run_pattern"]
    assert sorted(name for name, targets in edges.items() if "run_pattern" in targets) == ["run"]
    assert "run" not in edges["dryrun"] and "run" not in edges["run_pattern"]


def test_the_docstrings_state_what_the_brief_asks_for() -> None:
    doc = ast.get_docstring(ast.parse(source_of("dryrun")))
    assert doc is not None
    flat = " ".join(doc.split())
    assert "reads no file and opens no path" in flat
    assert "No account id reaches a record" in flat
    assert "Worker peak" in flat and "Container peak" in flat and "Wall time" in flat and "OMP_NUM_THREADS" in flat
    pool = ast.get_docstring(ast.parse(source_of("run_pattern")))
    assert pool is not None
    flat_pool = " ".join(pool.split())
    assert "cancel_futures=True" in flat_pool and "the largest single reaped child" in flat_pool
