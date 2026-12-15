"""Tests for `sandbox.checks.a5_signed_item2`, the check that the signed item 2 of the changed scan reproduces the
stored `scan.json` of a closed module (build brief 38, section 7).

SANDBOX, exploration, no claim. Every `scan.json` here is written by the test from hand-picked moments: the stored
figures are what `scan.item_2_from_moments` returns for them, which is what a scan record holds for a signed study.
Nothing here draws a random number.
"""

from __future__ import annotations

import ast
import copy
import json
import math
from pathlib import Path
from typing import Any

import pytest

from sandbox import scan
from sandbox.checks import a5_signed_item2 as check

MOMENTS = (
    # sharpe, days, skewness, kurtosis, lam
    (0.11, 1767, 0.3, 6.0, 1.2),
    (0.13, 1500, -0.4, 8.0, 1.0),
    (0.09, 900, 0.0, 3.0, 1.7),
)
TRIALS = 5_954
PROGRAM_COUNT = 4_500
NAN_MOMENTS = (2.0, 1767, 3.0, 1.0, 1.0)  # a radicand of -5: the probability is not a number


def stored_cell(record_id: str, moments: tuple[float, int, float, float, float]) -> dict[str, Any]:
    """The cell record of a signed study: its item 2 as `scan` writes it."""
    sharpe, days, skewness, kurtosis, lam = moments
    item, _ = scan.item_2_from_moments(sharpe, days, skewness, kurtosis, lam, TRIALS, PROGRAM_COUNT)
    return {"recordId": record_id, "status": "eligible", "items": {"2": item.as_json()}}


def write_scan(path: Path, cells: list[dict[str, Any]], *, study: str = "synthetic_study", **extra: Any) -> Path:
    path.write_text(json.dumps({"study": study, "cells": cells, **extra}, allow_nan=False) + "\n", encoding="utf-8")
    return path


def good_cells() -> list[dict[str, Any]]:
    cells = [stored_cell(f"cell-{index}", moments) for index, moments in enumerate(MOMENTS)]
    cells.append(stored_cell("cell-nan", NAN_MOMENTS))
    # A cell with no series, a cell that was never judged, and a short series hold no inputs and are not compared.
    cells.append(
        {
            "recordId": "cell-short",
            "status": "eligible",
            "items": {"2": {"outcome": "fail", "figure": {"days": 1}, "note": ""}},
        }
    )
    cells.append({"recordId": "cell-excluded", "status": "excluded", "items": {}})
    return cells


def run(paths: list[Path], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = check.main(["--scan-json", *(str(path) for path in paths)])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_recomputed_signed_item_equals_the_stored_one_in_every_cell(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = write_scan(tmp_path / "first.json", good_cells(), study="first_study")
    second = write_scan(tmp_path / "second.json", good_cells()[:2], study="second_study")

    code, out, err = run([first, second], capsys)

    assert code == 0 and err == ""
    assert f"{first}: study first_study, cells compared 4, equal 4" in out
    assert out.count("  largest relative difference of a compared figure: 0.000e+00") == 2
    assert f"{second}: study second_study, cells compared 2, equal 2" in out
    assert "differs" not in out


def test_the_stored_nan_of_a_cell_is_equal_to_the_recomputed_nan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cell = stored_cell("cell-nan", NAN_MOMENTS)
    figure = cell["items"]["2"]["figure"]
    assert figure["probability"] is None and figure["probabilityAtProgramCount"] is None  # the record's form of NaN
    null_form = write_scan(tmp_path / "null.json", [cell])
    literal = tmp_path / "literal.json"  # a record written by a writer that allows the NaN literal
    nan_cell = copy.deepcopy(cell)
    for key in ("probability", "probabilityAtProgramCount"):
        nan_cell["items"]["2"]["figure"][key] = math.nan
    literal.write_text(json.dumps({"study": "synthetic_study", "cells": [nan_cell]}), encoding="utf-8")
    assert "NaN" in literal.read_text(encoding="utf-8")

    code, out, _ = run([null_form, literal], capsys)

    assert code == 0
    assert out.count("cells compared 1, equal 1") == 2


def test_a_stored_null_against_a_recomputed_number_and_the_reverse_are_mismatches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    nulled = stored_cell("cell-a", MOMENTS[0])
    nulled["items"]["2"]["figure"]["probability"] = None
    numbered = stored_cell("cell-b", NAN_MOMENTS)
    numbered["items"]["2"]["figure"]["probability"] = 0.5

    code, out, _ = run([write_scan(tmp_path / "scan.json", [nulled, numbered])], capsys)

    assert code == 1
    assert "differs: cell-a: probability" in out and "differs: cell-b: probability" in out
    assert "cells compared 2, equal 0" in out


def test_one_changed_probability_gives_exit_1_names_the_id_and_the_key_and_prints_no_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cells = good_cells()
    changed = cells[1]["items"]["2"]["figure"]["probability"] * 1.000001
    cells[1]["items"]["2"]["figure"]["probability"] = changed

    code, out, err = run([write_scan(tmp_path / "scan.json", cells)], capsys)

    assert code == 1 and err == ""
    assert "cells compared 4, equal 3" in out
    assert "differs: cell-1: probability" in out
    assert out.count("differs") == 1
    for value in (changed, cells[0]["items"]["2"]["figure"]["observedSharpe"]):
        assert str(value) not in out


def test_every_compared_key_and_the_outcome_is_checked(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    keys = [
        "probability",
        "benchmark",
        "sharpeMinusBenchmark",
        "probabilityAtProgramCount",
        "benchmarkAtProgramCount",
    ]
    assert list(check.FIGURE_KEYS) == keys
    cells = []
    for key in keys:
        cell = stored_cell(f"cell-{key}", MOMENTS[0])
        cell["items"]["2"]["figure"][key] += 1e-6
        cells.append(cell)
    flipped = stored_cell("cell-outcome", MOMENTS[0])
    flipped["items"]["2"]["outcome"] = "pass" if flipped["items"]["2"]["outcome"] == "fail" else "fail"
    cells.append(flipped)
    inside = stored_cell("cell-inside", MOMENTS[0])  # a change under the tolerance is not a mismatch
    inside["items"]["2"]["figure"]["probability"] *= 1.0 + 1e-14
    cells.append(inside)

    code, out, _ = run([write_scan(tmp_path / "scan.json", cells)], capsys)

    assert code == 1
    for key in keys:
        assert f"differs: cell-{key}: {key}" in out
    assert "differs: cell-outcome: outcome" in out
    assert "cell-inside" not in out


def test_at_most_twenty_mismatches_are_listed(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cells = []
    for index in range(25):
        cell = stored_cell(f"cell-{index:02d}", MOMENTS[0])
        cell["items"]["2"]["figure"]["benchmark"] += 1e-3
        cells.append(cell)

    code, out, _ = run([write_scan(tmp_path / "scan.json", cells)], capsys)

    assert code == 1
    assert out.count("differs") == 20 and "and 5 more" in out
    assert "cells compared 25, equal 0" in out


def test_a_missing_input_key_leaves_the_cell_out_and_a_missing_figure_key_is_a_mismatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    no_input = stored_cell("cell-no-input", MOMENTS[0])
    del no_input["items"]["2"]["figure"]["lam"]
    no_figure = stored_cell("cell-no-figure", MOMENTS[0])
    del no_figure["items"]["2"]["figure"]["benchmarkAtProgramCount"]

    code, out, _ = run([write_scan(tmp_path / "scan.json", [no_input, no_figure])], capsys)

    assert code == 1
    assert "cells compared 1, equal 0" in out
    assert "differs: cell-no-figure: benchmarkAtProgramCount" in out and "cell-no-input" not in out


def test_a_file_of_another_shape_or_one_that_cannot_be_read_gives_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = write_scan(tmp_path / "good.json", good_cells(), study="good_study")
    wrong = {
        "not-json.json": "this is not json",
        "list.json": "[1, 2, 3]",
        "no-cells.json": json.dumps({"study": "x"}),
        "no-study.json": json.dumps({"cells": []}),
        "cell-no-id.json": json.dumps({"study": "x", "cells": [{"items": {}}]}),
        "cell-no-items.json": json.dumps({"study": "x", "cells": [{"recordId": "a"}]}),
        "item-no-figure.json": json.dumps(
            {"study": "x", "cells": [{"recordId": "a", "items": {"2": {"outcome": "pass"}}}]}
        ),
        "count-not-whole.json": json.dumps(
            {
                "study": "x",
                "cells": [
                    {
                        "recordId": "a",
                        "items": {
                            "2": {
                                "outcome": "pass",
                                "figure": {**stored_cell("a", MOMENTS[0])["items"]["2"]["figure"], "days": 1767.5},
                            }
                        },
                    }
                ],
            }
        ),
    }
    for name, text in wrong.items():
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")

        code, out, err = run([path], capsys)

        assert code == 2, name
        assert out == "" and err.startswith(f"refused: {path}"), name
        assert err.count("\n") == 1, name  # one line
    code, out, err = run([tmp_path / "absent.json"], capsys)
    assert code == 2 and out == "" and "refused" in err

    code, out, err = run([good, tmp_path / "list.json"], capsys)  # the readable file is still reported
    assert code == 2 and "study good_study, cells compared 4, equal 4" in out and "refused" in err


def test_the_skipped_cells_are_counted_by_kind(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write_scan(tmp_path / "scan.json", good_cells())

    code, out, _ = run([path], capsys)

    assert code == 0
    assert "  cells skipped: no item 2 1, item 2 without the seven inputs 1" in out


def test_a_file_in_which_no_cell_was_compared_gives_exit_1_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = write_scan(tmp_path / "empty.json", [])
    skipped = write_scan(tmp_path / "skipped.json", good_cells()[4:])

    code, out, err = run([empty], capsys)
    assert code == 1 and err == ""
    assert "cells compared 0, equal 0" in out and "no cell was compared" in out

    code, out, _ = run([skipped], capsys)
    assert code == 1
    assert "cells skipped: no item 2 1, item 2 without the seven inputs 1" in out and "no cell was compared" in out

    code, out, _ = run([write_scan(tmp_path / "good.json", good_cells()), empty], capsys)
    assert code == 1 and out.count("no cell was compared") == 1  # one file with a cell does not excuse the other


def test_the_command_line_requires_a_file() -> None:
    with pytest.raises(SystemExit) as raised:
        check.main([])
    assert raised.value.code == 2


def test_the_module_imports_no_reader_of_data() -> None:
    tree = ast.parse(Path(check.__file__).read_text(encoding="utf-8"))
    modules: set[str] = set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            modules.add(node.module or "")
            names.update(alias.name for alias in node.names)

    assert modules == {
        "__future__",
        "argparse",
        "json",
        "math",
        "sys",
        "collections.abc",
        "dataclasses",
        "pathlib",
        "typing",
        "sandbox",
    }
    # the one project module is the scan
    assert names - {"annotations", "Mapping", "Sequence", "dataclass", "field", "Path", "Any"} == {"scan"}
    source = Path(check.__file__).read_text(encoding="utf-8")
    for word in ("pyarrow", "pandas", "read_parquet", "read_table", "load_bars", "load_funding"):
        assert word not in source, word
