"""Tests for sandbox.k1_seeds: K1's seeds, the reserved list, the refusal and the grammar of a K1 line id.

SANDBOX, exploration, no claim. No test here builds a generator. The K1 seed values stand once, in the comparison table
`EXPECTED_OWN`, and the reserved values are handed only to `check_seed_table` and `refuse_reserved`, which compare them.
"""

from __future__ import annotations

import ast
import io
import json
import re
import subprocess
import sys
import tokenize
from pathlib import Path

import pytest

from sandbox import book, c1m_declaration, k1_rules, k1_seeds, x1_declaration, xs2_declaration
from sandbox.k1_seeds import SeedError
from sandbox.studies import c1m_carry_positioning, xs2_flow_activity

PY_ROOT = Path(__file__).resolve().parents[2]
TESTS_DIR = Path(__file__).resolve().parent

# The one comparison table of the K1 seed values (brief 33a, section 5.1).
EXPECTED_OWN = (
    ("CALIBRATION_SEED_X1", 20270125),
    ("MODULE_SEED", 20270126),
    ("SIGN_SEED", 20270127),
    ("CALIBRATION_TIMING_SEED", 20270128),
    ("CALIBRATION_SEED_C1M", 20270129),
    ("CALIBRATION_SEED_XS2", 20270131),
    ("TRIAL_SEED_X1", 60351),
    ("TRIAL_SEED_C1M", 60353),
    ("TRIAL_SEED_XS2", 60355),
    ("STUDY_TIMING_SEED", 515154),
)

FAMILIES = {
    "x1": x1_declaration.SIGNALS,
    "c1m": c1m_declaration.BOOK_SIGNALS,
    "xs2": xs2_declaration.SIGNALS,
}


def _all_ids(modules: tuple[str, ...]) -> list[str]:
    return [
        k1_seeds.line_id(module, signal, direction, delay)
        for module in modules
        for signal in FAMILIES[module]
        for direction in k1_seeds.DIRECTIONS
        for delay in k1_seeds.DELAYS
    ]


def _fresh_modules(statement: str) -> set[str]:
    """The names in `sys.modules` of a fresh interpreter after one statement, run from this worktree's package root."""
    code = f"import json, sys\n{statement}\nprint(json.dumps(sorted(sys.modules)))"
    done = subprocess.run([sys.executable, "-B", "-c", code], cwd=PY_ROOT, check=True, capture_output=True, text=True)
    return set(json.loads(done.stdout))


def _sandbox_modules(names: set[str]) -> set[str]:
    return {name for name in names if name == "sandbox" or name.startswith("sandbox.")}


def _calls_named(tree: ast.AST, name: str) -> list[ast.Call]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if (isinstance(func, ast.Name) and func.id == name) or (
                isinstance(func, ast.Attribute) and func.attr == name
            ):
                found.append(node)
    return found


# 1


def test_01_own_seeds_have_the_values_of_the_table_in_order() -> None:
    assert tuple((name, getattr(k1_seeds, name)) for name, _ in EXPECTED_OWN) == EXPECTED_OWN
    assert k1_seeds.OWN_SEEDS == tuple(value for _, value in EXPECTED_OWN)
    assert len(k1_seeds.OWN_SEEDS) == 10


# 2


def test_02_the_modules_tables_pass_and_the_reserved_list_has_no_repeat() -> None:
    k1_seeds.check_seed_table(k1_seeds.OWN_SEEDS, k1_seeds.SEEDS_OF_OTHERS)
    assert len(set(k1_seeds.RESERVED_SEEDS)) == len(k1_seeds.RESERVED_SEEDS)
    assert k1_seeds.RESERVED_SEEDS == k1_seeds.OWN_SEEDS + k1_seeds.SEEDS_OF_OTHERS


# 3


def test_03_seeds_of_others_equal_what_the_other_studies_declare() -> None:
    own = set(k1_seeds.OWN_SEEDS)
    xs2_own = {
        xs2_declaration.CALIBRATION_SEED,
        xs2_declaration.MODULE_SEED,
        xs2_declaration.SIGN_SEED,
        xs2_declaration.TIMING_SEED,
        xs2_declaration.TRIAL_SEED,
    }
    xs2_study = {
        xs2_flow_activity.TIMING_SEED,
        xs2_flow_activity.TIMING_MODULE_SEED,
        xs2_flow_activity.TIMING_SIGN_SEED,
        xs2_flow_activity.CAUSAL_SEED,
    }
    c1m_checks = {c1m_carry_positioning.CAUSAL_SEED + 1, c1m_carry_positioning.CAUSAL_SEED + 2}
    expected = (set(xs2_declaration.SEEDS_IN_USE) - own) | xs2_own | xs2_study | c1m_checks
    assert set(k1_seeds.SEEDS_OF_OTHERS) == expected
    assert set(k1_seeds.SEEDS_OF_OTHERS) >= set(c1m_declaration.SEEDS_IN_USE) - own
    assert set(xs2_declaration.SEEDS_IN_USE) <= set(k1_seeds.RESERVED_SEEDS)


# 4


def test_04_check_seed_table_refuses_a_bad_table() -> None:
    with pytest.raises(SeedError, match="own seeds repeat"):
        k1_seeds.check_seed_table((11, 11), (22,))
    with pytest.raises(SeedError, match="seeds of others repeat"):
        k1_seeds.check_seed_table((11,), (22, 22))
    with pytest.raises(SeedError, match="share a value"):
        k1_seeds.check_seed_table((11, 33), (22, 33))
    with pytest.raises(SeedError, match="plain int"):
        k1_seeds.check_seed_table((True,), (22,))
    with pytest.raises(SeedError, match="plain int"):
        k1_seeds.check_seed_table((11,), (22, False))
    with pytest.raises(SeedError, match="plain int"):
        k1_seeds.check_seed_table((11.0,), (22,))
    k1_seeds.check_seed_table((11, 33), (22, 44))


# 5


def test_05_refuse_reserved_refuses_each_reserved_value_and_only_those() -> None:
    reserved = set(k1_seeds.RESERVED_SEEDS)
    for seed in k1_seeds.RESERVED_SEEDS:
        with pytest.raises(SeedError, match="reserved") as info:
            k1_seeds.refuse_reserved(seed)
        numbers = {int(found) for found in re.findall(r"\d+", str(info.value))}
        assert seed in numbers
        assert numbers & reserved == {seed}
        k1_seeds.refuse_reserved(seed, allow=(seed,))
    first, second = k1_seeds.RESERVED_SEEDS[0], k1_seeds.RESERVED_SEEDS[1]
    with pytest.raises(SeedError, match="reserved"):
        k1_seeds.refuse_reserved(first, allow=(second,))
    k1_seeds.refuse_reserved(7)
    for bad in (True, 1.0, "7"):
        with pytest.raises(SeedError, match="plain int"):
            k1_seeds.refuse_reserved(bad)


# 6


def test_06_line_id_writes_the_examples_and_parse_inverts_it() -> None:
    assert k1_seeds.line_id("x1", "ret", "mom", 0) == "k1-fam-x1-ret-mom-d0"
    assert k1_seeds.line_id("c1m", "taker", "rev", 1) == "k1-fam-c1m-taker-rev-d1"
    assert x1_declaration.SIGNALS == ("ret", "res", "high")
    assert k1_seeds.line_id("c1m", "lsrTop", "mom", 0) == "k1-fam-c1m-lsrTop-mom-d0"
    for module in k1_seeds.MODULES:
        for signal in FAMILIES[module]:
            for direction in ("mom", "rev"):
                for delay in (0, 1):
                    text = k1_seeds.line_id(module, signal, direction, delay)
                    assert k1_seeds.parse_line_id(text) == (module, signal, direction, delay)


# 7


def test_07_the_ids_are_distinct_and_counted() -> None:
    three = _all_ids(("x1", "c1m", "xs2"))
    two = _all_ids(("x1", "c1m"))
    assert len(three) == len(set(three)) == 52
    assert len(two) == len(set(two)) == 44
    assert k1_seeds.BASELINE_ID not in three
    assert len(set([*three, k1_seeds.BASELINE_ID])) == 53
    assert len(set([*two, k1_seeds.BASELINE_ID])) == 45
    assert k1_seeds.BASELINE_ID == "k1-baseline-flat"
    assert k1_seeds.MODULES == ("x1", "c1m", "xs2") and k1_seeds.DELAYS == (0, 1)


# 8


def test_08_line_id_refuses_what_it_cannot_write() -> None:
    cases = [
        (("zz", "ret", "mom", 0), "module"),
        (("x1", "ret", "up", 0), "direction"),
        (("x1", "ret", "mom", 2), "delay"),
        (("x1", "ret", "mom", True), "delay"),
        (("x1", "", "mom", 0), "signal"),
        (("x1", "lsr-top", "mom", 0), "signal"),
        (("x1", "1ret", "mom", 0), "signal"),
        (("x1", "tbï", "mom", 0), "signal"),
        ((1, "ret", "mom", 0), "module"),
        (("x1", "ret", None, 0), "direction"),
        (("x1", 5, "mom", 0), "signal"),
    ]
    for args, word in cases:
        with pytest.raises(ValueError, match=word):
            k1_seeds.line_id(*args)
    assert k1_seeds.line_id("c1m", "lsrTop", "rev", 1) == "k1-fam-c1m-lsrTop-rev-d1"


# 9


def test_09_parse_line_id_refuses_what_line_id_could_not_write() -> None:
    texts = [
        k1_seeds.BASELINE_ID,
        "x1-ret-L1-S0-mom-H1-U30-q5-d0",
        "k1-fam-x1-ret-d0",
        "k1-fam-x1-ret-mom-d0-x",
        "k1-fam-x1-ret-mom-d2",
        "k1-fam-x1-ret-mom-d01",
        " k1-fam-x1-ret-mom-d0",
        "k1-fam-x1-ret-mom-d0 ",
        "k1-fam-x1-ret-mom-d0\n",
        "K1-FAM-X1-RET-MOM-D0",
        "",
    ]
    for text in texts:
        with pytest.raises(ValueError, match="line id"):
            k1_seeds.parse_line_id(text)
    with pytest.raises(ValueError, match="line id"):
        k1_seeds.parse_line_id(5)


# 10


def test_10_directions_are_the_books() -> None:
    assert k1_seeds.DIRECTIONS == book.DIRECTIONS


# 11


def test_11_a_fresh_interpreter_imports_no_numpy_for_the_seeds_and_one_module_more_for_the_rules() -> None:
    seeds_loaded = _fresh_modules("import sandbox.k1_seeds")
    assert not any(name == "numpy" or name.startswith("numpy.") for name in seeds_loaded)
    assert _sandbox_modules(seeds_loaded) == {"sandbox", "sandbox.k1_seeds"}

    book_loaded = _sandbox_modules(_fresh_modules("import sandbox.book"))
    rules_loaded = _sandbox_modules(_fresh_modules("import sandbox.k1_rules"))
    assert book_loaded ^ rules_loaded == {"sandbox.k1_rules"}
    assert "sandbox.k1_rules" in rules_loaded
    assert not any(name.startswith("sandbox.studies") for name in rules_loaded)
    assert "sandbox.k1_seeds" not in rules_loaded


# 12


def test_12_the_sources_import_only_what_the_brief_allows() -> None:
    seeds_tree = ast.parse(Path(k1_seeds.__file__).read_text())
    for node in ast.walk(seeds_tree):
        if isinstance(node, ast.Import):
            roots = [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            roots = [(node.module or "").split(".")[0]]
        else:
            continue
        for root in roots:
            assert root in sys.stdlib_module_names
            assert root not in ("numpy", "sandbox")
    assert _calls_named(seeds_tree, "default_rng") == []

    rules_path = Path(k1_rules.__file__)
    rules_source = rules_path.read_text()
    rules_tree = ast.parse(rules_source)
    allowed = {"__future__", "math", "dataclasses", "typing", "collections.abc", "numpy", "sandbox.book"}
    imported: set[str] = set()
    for node in ast.walk(rules_tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            if node.module == "sandbox":
                imported.update(f"sandbox.{alias.name}" for alias in node.names)
            else:
                imported.add(node.module or "")
    assert imported <= allowed
    assert {"numpy", "sandbox.book"} <= imported
    assert not any(name.startswith("sandbox.studies") for name in imported)
    assert _calls_named(rules_tree, "default_rng") == []
    assert _calls_named(rules_tree, "open") == []
    for node in ast.walk(rules_tree):
        if isinstance(node, ast.Name):
            assert node.id != "k1_seeds"
        if isinstance(node, ast.Attribute):
            assert node.attr != "k1_seeds"
    for token in tokenize.generate_tokens(io.StringIO(rules_source).readline):
        if token.type == tokenize.NUMBER:
            digits = token.string.replace("_", "")
            assert not (digits.isdigit() and len(digits) >= 5), token.string


# 13


def test_13_every_generator_of_the_two_test_files_is_built_from_the_test_seed() -> None:
    checked = 0
    for name in ("test_sandbox_k1_seeds.py", "test_sandbox_k1_rules.py"):
        tree = ast.parse((TESTS_DIR / name).read_text())
        for call in _calls_named(tree, "default_rng"):
            checked += 1
            assert len(call.args) == 1 and not call.keywords
            argument = call.args[0]
            assert isinstance(argument, ast.List)
            first = argument.elts[0]
            assert isinstance(first, ast.Constant) and first.value == 20261201
    assert checked >= 1
