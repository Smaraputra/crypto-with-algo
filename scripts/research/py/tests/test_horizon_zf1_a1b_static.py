"""Static tests of horizon.zf1.accumulate (Part A1b): it holds no number of its own beyond 0, 1, 2 and 0.5, none of the
price column names as a string, no file reader and no import of `prices`. They read the file's text and its syntax tree
and start nothing.
"""

from __future__ import annotations

import ast

from tests.test_horizon_zf1_a0_imports import PACKAGE_DIR, PERMITTED_NUMBERS, imported, zf1_edges
from tests.test_horizon_zf1_a1_static import literal_problems, open_day_file_problems, reader_problems

ACCUMULATE = PACKAGE_DIR / "accumulate.py"
STRING_COLUMNS = {"price", "size", "usdc_amount"}


def _text() -> str:
    return ACCUMULATE.read_text(encoding="utf-8")


def test_accumulate_holds_no_number_of_its_own_beyond_the_permitted_ones() -> None:
    tree = ast.parse(_text())
    numbers = [
        node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, int | float)
    ]
    assert numbers, "the literal test must see some numbers"
    assert [value for value in numbers if value not in PERMITTED_NUMBERS] == []


def test_accumulate_holds_no_price_column_name_as_a_string() -> None:
    tree = ast.parse(_text())
    strings = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    assert strings, "the string test must see some strings"
    assert strings.isdisjoint(STRING_COLUMNS)


def test_accumulate_passes_the_reader_the_open_day_file_and_the_literal_rules_of_part_a1a() -> None:
    text = _text()
    assert reader_problems(text) == []
    assert open_day_file_problems(text) == []
    assert literal_problems("accumulate", text) == []


def test_accumulate_does_not_import_prices_or_the_modules_that_read_files() -> None:
    edges = zf1_edges(imported(_text()), {path.stem for path in PACKAGE_DIR.glob("*.py")})
    assert "prices" not in edges
    assert edges.isdisjoint({"data", "checks", "spread", "run"})
