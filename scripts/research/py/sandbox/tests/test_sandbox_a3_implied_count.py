"""Tests for `sandbox.checks.a3_implied_count`, the implied independent count of the cells of a closed module (build
brief 39).

SANDBOX, exploration, no claim. Two kinds of test. The arithmetic (`implied_count`, `build_report`) runs on series built
here from seeded draws, and is compared with `numpy.corrcoef` and `numpy.quantile` computed in the test. The loader
and the command run on the synthetic X1 run of `test_sandbox_scan_x1.py`, whose fixtures are imported.

Seeds: 39,000 to 39,999 only, each written out as a literal (no seed is ever the result of an arithmetic operation),
and no seed of `sandbox/k1_seeds.py` or `sandbox/ab1_declaration.py`. The map:

    39,001  two identical series, and one series against its negative
    39,002  twenty independent series
    39,003  eight series with one common factor
    39,004  the series of unequal coverage
    39,005  the series of the drops
    39,006  the keys of the result
    39,007  the quantiles
    39,008  the report by timeframe
"""

from __future__ import annotations

import ast
import dataclasses
import importlib
import json
import stat
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import test_sandbox_scan_x1 as sx
from test_sandbox_scan_x1 import cut_registry, planted_run, root

from sandbox import ab1_declaration, scan
from sandbox.checks import a3_implied_count as a3

# The fixtures of the cut X1 run, imported by name so that pytest finds them here (`root` is a fresh copy of the run's
# output root for each test). Naming them once keeps the imports used.
X1_RUN_FIXTURES = (cut_registry, planted_run, root)

DAY_MS = 86_400_000
FIRST_DAY_MS = 19_000 * DAY_MS
STUDY = sx.STUDY
LOGGED = sx.LOGGED
REAL_M1 = scan.STUDIES["m1_atlas"]
RESULT_KEYS = [
    "cells",
    "droppedCells",
    "pairs",
    "pairsDroppedShort",
    "pairsDroppedNoVariance",
    "averageCorrelation",
    "impliedIndependentCount",
    "correlationMin",
    "correlationQ25",
    "correlationMedian",
    "correlationQ75",
    "correlationMax",
    "shortestDays",
    "longestDays",
]
REPORT_KEYS = ["mark", "what", "study", "runId", "minDays", "skippedCells", "all", "byTimeframe", "unreliable", "note"]
SKIPPED_KEYS = ["not a trial", "no row", "timeframe not loaded", "no series"]
FORBIDDEN_NAMES = frozenset(
    {
        "item_1",
        "item_2",
        "item_3",
        "item_4",
        "item_5",
        "item_6",
        "item_7",
        "item_2_module",
        "_judge_cell",
        "evaluate_run",
        "run_scan",
        "ordered_qualifying",
        "combine",
    }
)


def cell(values: np.ndarray, first: int = 0, timeframe: str = "1d") -> dict[str, Any]:
    """A series as `implied_count` takes it: consecutive days from day `first` of the test calendar."""
    days = FIRST_DAY_MS + (first + np.arange(len(values), dtype=np.int64)) * DAY_MS
    return {"timeframe": timeframe, "days": days, "drift_free": np.asarray(values, dtype=np.float64)}


def upper_triangle(columns: list[np.ndarray]) -> np.ndarray:
    """The pairwise correlations of equal-length series, each unordered pair once, from `numpy.corrcoef`."""
    matrix = np.corrcoef(np.vstack(columns))
    return matrix[np.triu_indices(len(columns), k=1)]


# 1. Identical series, opposite series


def test_two_identical_series_give_r_1_and_a_count_of_1_and_opposite_series_give_r_minus_1_and_3() -> None:
    values = np.random.default_rng(39_001).standard_normal(400)

    same = a3.implied_count({"a": cell(values), "b": cell(values)})
    opposite = a3.implied_count({"a": cell(values), "b": cell(-values)})

    assert same["cells"] == 2 and same["pairs"] == 1
    assert same["averageCorrelation"] == pytest.approx(1.0, abs=1e-12)
    assert same["impliedIndependentCount"] == pytest.approx(1.0, abs=1e-12)
    assert opposite["averageCorrelation"] == pytest.approx(-1.0, abs=1e-12)
    assert opposite["impliedIndependentCount"] == pytest.approx(-1 + 2 * 2, abs=1e-12)


# 2. Independent series


def test_independent_series_give_r_near_0_and_a_count_near_k() -> None:
    k = 20
    draws = np.random.default_rng(39_002).standard_normal((k, 2_000))
    columns = [draws[index] for index in range(k)]

    out = a3.implied_count({f"c{index}": cell(column) for index, column in enumerate(columns)})

    assert out["cells"] == k and out["pairs"] == k * (k - 1) // 2
    assert abs(out["averageCorrelation"]) < 0.05
    assert out["impliedIndependentCount"] == pytest.approx(k, rel=0.10)
    assert out["averageCorrelation"] == pytest.approx(float(np.mean(upper_triangle(columns))), abs=1e-12)


# 3. A common factor


def test_series_with_a_common_factor_follow_the_mean_of_corrcoef_and_the_formula_exactly() -> None:
    k, loading, days = 8, 0.6, 1_500
    rng = np.random.default_rng(39_003)
    factor = rng.standard_normal(days)
    columns = [loading * factor + np.sqrt(1 - loading**2) * rng.standard_normal(days) for _ in range(k)]

    out = a3.implied_count({f"c{index}": cell(column) for index, column in enumerate(columns)})

    r = out["averageCorrelation"]
    assert r == pytest.approx(float(np.mean(upper_triangle(columns))), abs=1e-12)
    assert r == pytest.approx(loading**2, abs=0.1)
    assert out["impliedIndependentCount"] == r + (1 - r) * k


# 4. Unequal coverage


def _uneven() -> tuple[dict[str, dict[str, Any]], list[np.ndarray]]:
    """Three series: `a` on days 0 to 399, `b` on days 300 to 699 (100 common days with `a`), `c` on days 0 to 699."""
    rng = np.random.default_rng(39_004)
    c = rng.standard_normal(700)
    a = 0.5 * c[:400] + rng.standard_normal(400)
    b = -0.4 * c[300:] + rng.standard_normal(400)
    series = {"a": cell(a, 0), "b": cell(b, 300), "c": cell(c, 0)}
    return series, [a, b, c]


def test_a_pair_uses_the_common_days_only() -> None:
    series, (a, b, c) = _uneven()

    out = a3.implied_count(series, min_days=50)

    ab = np.corrcoef(a[300:], b[:100])[0, 1]
    ac = np.corrcoef(a, c[:400])[0, 1]
    bc = np.corrcoef(b, c[300:])[0, 1]
    assert out["cells"] == 3 and out["pairs"] == 3 and out["pairsDroppedShort"] == 0
    assert out["averageCorrelation"] == pytest.approx(float(np.mean([ab, ac, bc])), abs=1e-12)


def test_a_pair_under_min_days_is_dropped_and_counted_and_r_is_the_mean_of_the_rest() -> None:
    series, (a, b, c) = _uneven()

    out = a3.implied_count(series, min_days=250)

    ac = np.corrcoef(a, c[:400])[0, 1]
    bc = np.corrcoef(b, c[300:])[0, 1]
    assert out["cells"] == 3 and out["pairs"] == 2
    assert out["pairsDroppedShort"] == 1 and out["pairsDroppedNoVariance"] == 0
    assert out["averageCorrelation"] == pytest.approx(float(np.mean([ac, bc])), abs=1e-12)
    assert out["shortestDays"] == 400 and out["longestDays"] == 700


def test_a_pair_with_no_variance_on_its_common_days_is_dropped_and_counted_apart() -> None:
    rng = np.random.default_rng(39_004)
    full = rng.standard_normal(600)
    flat_then_moving = np.concatenate([np.full(300, 0.5), rng.standard_normal(300)])
    first_half = rng.standard_normal(300)
    series = {"a": cell(flat_then_moving, 0), "b": cell(first_half, 0), "c": cell(full, 0)}

    out = a3.implied_count(series, min_days=250)

    ac = np.corrcoef(flat_then_moving, full)[0, 1]
    bc = np.corrcoef(first_half, full[:300])[0, 1]
    assert out["cells"] == 3 and out["pairs"] == 2
    assert out["pairsDroppedShort"] == 0 and out["pairsDroppedNoVariance"] == 1
    assert out["averageCorrelation"] == pytest.approx(float(np.mean([ac, bc])), abs=1e-12)


# 5. Drops and refusals


def test_cells_are_dropped_by_reason_counted_and_not_in_m() -> None:
    rng = np.random.default_rng(39_005)
    with_nan = rng.standard_normal(400)
    with_nan[7] = np.nan
    with_inf = rng.standard_normal(400)
    with_inf[8] = np.inf
    series = {
        "ok1": cell(rng.standard_normal(400)),
        "ok2": cell(rng.standard_normal(400)),
        "short": cell(rng.standard_normal(100)),
        "nan": cell(with_nan),
        "inf": cell(with_inf),
        "flat": cell(np.full(400, 0.25)),
    }

    out = a3.implied_count(series)

    assert out["cells"] == 2
    assert out["droppedCells"] == {"short": 1, "not finite": 2, "no variance": 1}
    assert list(out["droppedCells"]) == ["short", "not finite", "no variance"]


def test_fewer_than_two_cells_left_raises() -> None:
    rng = np.random.default_rng(39_005)
    series = {"ok": cell(rng.standard_normal(400)), "short": cell(rng.standard_normal(100))}

    with pytest.raises(scan.ScanError, match="fewer than 2 cells"):
        a3.implied_count(series)
    with pytest.raises(scan.ScanError):
        a3.implied_count({})


def test_no_kept_pair_raises() -> None:
    rng = np.random.default_rng(39_005)
    series = {"a": cell(rng.standard_normal(300), 0), "b": cell(rng.standard_normal(300), 300)}

    with pytest.raises(scan.ScanError, match="no pair"):
        a3.implied_count(series, min_days=250)


def test_a_series_with_days_that_do_not_increase_or_a_wrong_shape_or_a_bad_min_days_is_refused() -> None:
    rng = np.random.default_rng(39_005)
    good = cell(rng.standard_normal(300))
    repeated = cell(rng.standard_normal(300))
    repeated["days"][5] = repeated["days"][4]
    shorter = {"days": good["days"][:200], "drift_free": good["drift_free"]}

    with pytest.raises(scan.ScanError, match="increasing"):
        a3.implied_count({"a": good, "b": repeated})
    with pytest.raises(scan.ScanError, match="shape"):
        a3.implied_count({"a": good, "b": shorter})
    with pytest.raises(scan.ScanError, match="min-days"):
        a3.implied_count({"a": good, "b": cell(rng.standard_normal(300))}, min_days=1)


# 6. The result holds no record id


def _strings_of(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for key, item in value.items() for text in (*_strings_of(key), *_strings_of(item))]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in _strings_of(item)]
    return []


def test_the_keys_are_a_literal_list_and_no_string_in_the_result_holds_a_record_id() -> None:
    rng = np.random.default_rng(39_006)
    ids = ["x1-secret-id-aaa", "x1-secret-id-bbb", "x1-secret-id-ccc"]
    series = {record_id: cell(rng.standard_normal(300)) for record_id in ids}

    out = a3.implied_count(series)

    assert list(out) == RESULT_KEYS
    for text in _strings_of(out):
        assert not any(record_id in text for record_id in ids)
    assert all(not isinstance(value, np.generic) for value in out.values())
    assert json.dumps(out, allow_nan=False)


# 7. Quantiles


def test_the_quantiles_are_numpy_quantiles_of_the_kept_pairwise_correlations() -> None:
    rng = np.random.default_rng(39_007)
    factor = rng.standard_normal(500)
    columns = [0.4 * factor + rng.standard_normal(500) for _ in range(6)]

    out = a3.implied_count({f"c{index}": cell(column) for index, column in enumerate(columns)})

    kept = upper_triangle(columns)
    expected = np.quantile(kept, [0.0, 0.25, 0.5, 0.75, 1.0])
    got = [out[key] for key in RESULT_KEYS[7:12]]
    assert out["pairs"] == len(kept) == 15
    assert got == pytest.approx(list(expected), abs=1e-12)
    assert out["shortestDays"] == out["longestDays"] == 500


# The report


def test_the_report_has_the_keys_in_order_lists_a_timeframe_of_one_cell_apart_and_flags_an_unreliable_count() -> None:
    rng = np.random.default_rng(39_008)
    kept = {
        "a": cell(rng.standard_normal(300), 0, "1d"),
        "b": cell(rng.standard_normal(300), 0, "1d"),
        "c": cell(rng.standard_normal(300), 0, "4h"),
    }
    skipped = dict.fromkeys(SKIPPED_KEYS, 0)

    report = a3.build_report("some_study", "some-run", kept, skipped, 250)

    assert list(report) == [*REPORT_KEYS[:8], "byTimeframeSkipped", "unreliable", "note"]
    assert report["mark"] == "SANDBOX, exploration, no claim"
    assert report["study"] == "some_study" and report["runId"] == "some-run" and report["minDays"] == 250
    assert list(report["skippedCells"]) == SKIPPED_KEYS
    assert list(report["byTimeframe"]) == ["1d"] and report["byTimeframe"]["1d"]["cells"] == 2
    assert report["byTimeframeSkipped"] == {"4h": 1}
    assert report["all"]["cells"] == 3
    assert report["unreliable"] is False and report["note"] == ""

    crowded = {name: cell(rng.standard_normal(300), 0, "1d") for name in ("a", "b", "c", "d")}
    crowded.update({f"e{index}": cell(rng.standard_normal(300), 0, "1d") for index in range(150)})
    unreliable = a3.build_report("some_study", "some-run", crowded, skipped, 250)
    assert unreliable["all"]["cells"] == 154 and unreliable["all"]["shortestDays"] == 300
    assert unreliable["unreliable"] is True
    assert unreliable["note"] == "UNRELIABLE: M is close to the number of days"
    assert "byTimeframeSkipped" not in unreliable


# 8. The loader on a synthetic X1 run


def _run_id(out_root: Path) -> str:
    return sx._run_dir(out_root).name


def _expected_series(out_root: Path) -> dict[str, scan.SeriesBuild]:
    """The series of every cell that the scan would read, built here call by call from the stored run."""
    spec = scan.STUDIES[STUDY]
    (run,) = scan.complete_runs(out_root, spec.logged_name)
    run_dir = sx._run_dir(out_root)
    config = spec.config_of(run_dir)
    market = spec.load(config, run.rows[0])
    rows = {str(row["recordId"]): row for row in run.rows}
    reader = importlib.import_module(spec.reader)
    series_of = reader.series_reader(run_dir, market, rows)
    judged = reader.judged_rows(rows)
    out = {}
    for one in spec.cells:
        row = judged.get(one.record_id)
        if row is None or row.get("kind") != "trial" or one.timeframe not in market.bars:
            continue
        if not any(figure.get("label") == "perp" for figure in row.get("figures", [])):
            continue
        built = series_of(one.record_id, one.timeframe)
        if built.has_series:
            out[one.record_id] = built
    return out


def test_load_series_returns_one_entry_per_trial_cell_with_a_series(root: Path) -> None:
    expected = _expected_series(root)

    kept, skipped = a3.load_series(root, STUDY, _run_id(root))

    assert expected and list(kept) == list(expected)
    assert list(skipped) == SKIPPED_KEYS
    assert len(kept) + sum(skipped.values()) == len(scan.STUDIES[STUDY].cells)
    for record_id, built in expected.items():
        assert kept[record_id]["timeframe"] == "1d"
        assert np.array_equal(kept[record_id]["days"], built.days)
        assert np.array_equal(kept[record_id]["drift_free"], built.drift_free)


def test_load_series_keeps_the_cells_the_scan_calls_eligible_with_the_day_counts_of_the_scan_record(root: Path) -> None:
    kept, _ = a3.load_series(root, STUDY, _run_id(root))

    paths = scan.run_scan(root, STUDY, 4_500, now=lambda: sx.SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    eligible = {one["recordId"]: one for one in record["cells"] if one["status"] == "eligible"}
    assert a3.read_scan_record(paths[0]) == (STUDY, _run_id(root))
    assert eligible and list(kept) == list(eligible)
    for record_id, entry in kept.items():
        assert len(entry["days"]) == eligible[record_id]["series"]["days"]
        assert entry["timeframe"] == eligible[record_id]["timeframe"]


def test_a_run_that_did_not_plan_the_charged_records_of_the_registry_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (pick,) = scan.complete_runs(root, LOGGED)
    more = dataclasses.replace(pick, planned_configurations=pick.planned_configurations + 1)
    other = dataclasses.replace(pick, planned_ids=frozenset({*pick.planned_ids, "x1-not-in-the-registry"}))

    for changed in (more, other):
        monkeypatch.setattr(scan, "complete_runs", lambda *args, changed=changed: [changed])
        with pytest.raises(scan.ScanError, match="did not plan"):
            a3.load_series(root, STUDY, _run_id(root))


# 9. The command end to end


def _write_scan_record(path: Path, payload: dict[str, Any]) -> Path:
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    return path


def _command(
    out_root: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    record: dict[str, Any] | None = None,
    report: Path | None = None,
) -> tuple[int, str, str, Path]:
    if record is None:
        record = {"study": STUDY, "runId": _run_id(out_root), "cells": []}
    target = report if report is not None else tmp_path / "count.json"
    code = a3.main(
        [
            "--out-root",
            str(out_root),
            "--scan-json",
            str(_write_scan_record(tmp_path / "scan.json", record)),
            "--report",
            str(target),
        ]
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err, target


def _numbers_of(value: Any) -> list[float]:
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [value]
    if isinstance(value, dict):
        return [number for item in value.values() for number in _numbers_of(item)]
    return []


def test_the_command_writes_a_report_with_mode_600_and_prints_the_path_and_one_line(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err, report = _command(root, tmp_path, capsys)

    assert code == 0 and err == ""
    assert out == f"{report}\ncount written\n"
    assert stat.S_IMODE(report.stat().st_mode) == 0o600
    text = report.read_text(encoding="utf-8")
    payload = json.loads(text)
    assert text.startswith('{\n  "mark": "SANDBOX, exploration, no claim"') and text.endswith("}\n")
    assert list(payload) == REPORT_KEYS
    assert payload["study"] == STUDY and payload["runId"] == _run_id(root) and payload["minDays"] == 250
    assert list(payload["skippedCells"]) == SKIPPED_KEYS
    assert list(payload["all"]) == RESULT_KEYS
    assert payload["all"]["cells"] == len(a3.load_series(root, STUDY, _run_id(root))[0])
    assert list(payload["byTimeframe"]) == ["1d"]
    assert payload["unreliable"] is False and payload["note"] == ""
    # No figure of the report reaches the terminal: the output is the path and the one line, as written above, and no
    # fractional number of the report appears in it.
    for number in _numbers_of(payload):
        if isinstance(number, float) and not number.is_integer():
            assert repr(number) not in out and repr(number) not in err
    assert sorted(path.name for path in tmp_path.iterdir()) == ["count.json", "out", "scan.json"]


def test_the_command_takes_min_days_from_the_command_line(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "count.json"
    record = _write_scan_record(tmp_path / "scan.json", {"study": STUDY, "runId": _run_id(root)})

    code = a3.main(["--out-root", str(root), "--scan-json", str(record), "--report", str(target), "--min-days", "100"])

    assert code == 0 and json.loads(target.read_text(encoding="utf-8"))["minDays"] == 100
    capsys.readouterr()


# 10. Refusals


def _refused(code: int, out: str, err: str) -> None:
    assert code == 2 and out == ""
    assert err.startswith("count refused: ") and err.count("\n") == 1 and err.endswith("\n")


def test_a_report_inside_the_output_root_is_refused(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err, report = _command(root, tmp_path, capsys, report=root / "count.json")

    _refused(code, out, err)
    assert not report.exists()


def test_an_existing_report_is_refused_and_left_as_it_was(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    existing = tmp_path / "existing.json"
    existing.write_text("kept\n", encoding="utf-8")

    code, out, err, _ = _command(root, tmp_path, capsys, report=existing)

    _refused(code, out, err)
    assert existing.read_text(encoding="utf-8") == "kept\n"


def test_a_scan_record_without_a_run_id_is_refused(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err, report = _command(root, tmp_path, capsys, record={"study": STUDY, "cells": []})

    _refused(code, out, err)
    assert not report.exists()


def test_a_scan_record_that_is_not_json_is_refused(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("not json\n", encoding="utf-8")
    target = tmp_path / "count.json"

    code = a3.main(["--out-root", str(root), "--scan-json", str(broken), "--report", str(target)])

    captured = capsys.readouterr()
    _refused(code, captured.out, captured.err)
    assert not target.exists()


def test_a_run_id_that_is_not_a_complete_run_is_refused(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err, report = _command(root, tmp_path, capsys, record={"study": STUDY, "runId": "20261213T000000Z-none"})

    _refused(code, out, err)
    assert not report.exists()


def test_a_study_that_is_not_registered_is_refused(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err, report = _command(root, tmp_path, capsys, record={"study": "no_such_study", "runId": "x"})

    _refused(code, out, err)
    assert not report.exists()


def test_a_study_without_a_reader_is_refused(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert REAL_M1.reader is None
    monkeypatch.setattr(scan, "STUDIES", {"m1_atlas": REAL_M1})

    code, out, err, report = _command(root, tmp_path, capsys, record={"study": "m1_atlas", "runId": "x"})

    _refused(code, out, err)
    assert "reader" in err and not report.exists()


def test_a_min_days_under_2_is_refused(root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    record = _write_scan_record(tmp_path / "scan.json", {"study": STUDY, "runId": _run_id(root)})

    code = a3.main(
        ["--out-root", str(root), "--scan-json", str(record), "--report", str(tmp_path / "c.json"), "--min-days", "1"]
    )

    captured = capsys.readouterr()
    _refused(code, captured.out, captured.err)


# 11. Any other error names its type only


def test_an_unexpected_error_prints_the_type_of_the_error_and_nothing_of_its_message(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("0.123456")

    monkeypatch.setattr(a3, "load_series", explode)

    code, out, err, report = _command(root, tmp_path, capsys)

    assert code == 2 and out == ""
    assert err == "count failed: ValueError\n"
    assert "0.123456" not in out + err and "Traceback" not in out + err
    assert not report.exists()
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "scan.json"]


# 12. The command judges no cell


def names_used(source: str) -> set[str]:
    """Every name that the source refers to: names, attributes, imports, definitions, keywords and string constants."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.alias):
            found.update(part for part in (node.name, node.asname) if part)
            found.update(node.name.split("."))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, ast.keyword) and node.arg:
            found.add(node.arg)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add(node.value)
    return found


def test_the_command_references_no_name_of_the_scan_that_judges() -> None:
    source = Path(a3.__file__).read_text(encoding="utf-8")

    assert names_used(source) & FORBIDDEN_NAMES == set()
    # The reading itself sees a planted breach.
    assert names_used("scan.evaluate_run(1)") & FORBIDDEN_NAMES == {"evaluate_run"}
    assert names_used("from sandbox.scan import item_3") & FORBIDDEN_NAMES == {"item_3"}
    assert names_used("getattr(scan, 'combine')") & FORBIDDEN_NAMES == {"combine"}
    assert names_used("run_scan = 1") & FORBIDDEN_NAMES == {"run_scan"}


# 13. Seeds

DRAWING_CALLS = {"default_rng", "RandomState", "seed", "SeedSequence", "Generator"}


def seed_problems(source: str, low: int, high: int) -> list[str]:
    """Every argument of a call that draws must be an integer literal from `low` to `high`: no name, no arithmetic."""
    problems = []
    for call in ast.walk(ast.parse(source)):
        if not isinstance(call, ast.Call):
            continue
        name = getattr(call.func, "attr", getattr(call.func, "id", ""))
        if name not in DRAWING_CALLS:
            continue
        for argument in [*call.args, *(keyword.value for keyword in call.keywords)]:
            literal = isinstance(argument, ast.Constant) and type(argument.value) is int
            if not literal or not low <= argument.value <= high:
                problems.append(f"line {argument.lineno}: the seed of {name} is not a literal from {low} to {high}")
    return problems


def int_literals(source: str) -> set[int]:
    return {
        node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and type(node.value) is int
    }


def test_this_test_file_draws_on_its_own_seeds_only() -> None:
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)
    source = Path(__file__).read_text(encoding="utf-8")

    assert "default_rng" in source
    assert seed_problems(source, 39_000, 39_999) == []
    assert int_literals(source).isdisjoint(forbidden)
    # The scan itself sees a planted breach.
    assert seed_problems("np.random.default_rng(20270211)", 39_000, 39_999) != []
    assert seed_problems("np.random.default_rng(seed)", 39_000, 39_999) != []
    assert seed_problems("np.random.default_rng(39_000 + 1)", 39_000, 39_999) != []
    assert seed_problems("np.random.default_rng(38_999)", 39_000, 39_999) != []
    assert seed_problems("np.random.default_rng(39_500)", 39_000, 39_999) == []
