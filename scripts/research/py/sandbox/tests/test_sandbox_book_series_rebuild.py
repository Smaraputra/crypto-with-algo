"""Tests for `sandbox.checks.book_series_rebuild`, the second build of the book series (build brief 48, draft 2).

SANDBOX, exploration, no claim. Two kinds of test. The comparison, the summary and the report run on small hand panels
whose expected figures are written out here with their arithmetic in a comment. The loader and the command run on the
synthetic X1 run of `test_sandbox_scan_x1.py` (fixtures imported) and on the holey panel of
`test_sandbox_c2_twin_cost.py`. No test of this file draws a random number and none uses a seed.
"""

from __future__ import annotations

import ast
import json
import math
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
import test_sandbox_scan_x1 as sx
from test_sandbox_c2_twin_cost import (
    HOLEY_DELISTED,
    HOLEY_GAP,
    HOLEY_GAPPED,
    HOLEY_LAST_BAR,
    _holey_panel,
)
from test_sandbox_scan_x1 import cut_registry, planted_run, root

from r4 import stats as r4_stats
from sandbox import EXPLORE_END_MS, book, c1m_declaration, scan, x1_cells
from sandbox.checks import book_series_core as core
from sandbox.checks import book_series_rebuild as rb
from sandbox.checks import c2_twin_cost as c2

# The fixtures of the cut X1 run, imported by name so that pytest finds them here (`root` is a fresh copy of the run's
# output root for each test). Naming them once keeps the imports used.
X1_RUN_FIXTURES = (cut_registry, planted_run, root)

DAY_MS = 86_400_000
HOUR_MS = 3_600_000
BASE = 19_000 * DAY_MS
STUDY = sx.STUDY
NAN = float("nan")
ANNUAL = math.sqrt(365)
REPORT_KEYS = [
    "mark",
    "what",
    "study",
    "runId",
    "skippedLines",
    "lines",
    "panelSale",
    "notes",
    "summary",
    "rows",
]
SALE_KEYS = [
    "salePairs",
    "final",
    "inside",
    "insideHoleDaysMin",
    "lastPanelDay",
    "insideLatestReopenDay",
    "daysFromExploreEnd",
]
COMPARE_KEYS = [
    "days",
    "twins",
    "maxAbsDiffGross",
    "maxAbsDiffCost",
    "maxAbsDiffFunding",
    "maxAbsDiffNet",
    "maxAbsDiffTestedGross",
    "maxAbsDiffTestedNet",
    "maxAbsDiffCoinFunding",
    "meanDiffNet",
    "meanDiffTestedNet",
    "sharpeDiffAnnual",
    "tradedMismatch",
    "weightWithoutBar",
    "exitBelowHeld",
    "exitAboveHeld",
    "heldFinal",
    "heldInside",
    "finalExposureADay",
    "finalSharpePerUnitMoveAnnual",
    "insideMeanShift",
    "insideSharpeShiftAnnual",
]
DIFF_KEYS = [key for key in COMPARE_KEYS if key.startswith("maxAbsDiff")]
COUNT_KEYS = ["tradedMismatch", "weightWithoutBar", "exitBelowHeld", "exitAboveHeld"]
SUMMARY_KEYS = [
    *DIFF_KEYS,
    "largestAbsSharpeDiffAnnual",
    *COUNT_KEYS,
    "linesWithHeldFinal",
    "linesWithHeldInside",
    "largestFinalSharpePerUnitMoveAnnual",
    "largestAbsInsideSharpeShiftAnnual",
]
NOT_USED_BY_THE_COMMAND = (
    "prepared.R",
    "last_bar",
    "rate_open",
    "rate_intraday",
    "run_book",
    "build_series",
    "daily_returns",
    "funding_arrays",
)
DRAWING_CALLS = {"default_rng", "RandomState", "seed", "SeedSequence", "Generator"}
NOTE_WEIGHTS = (
    "A second build from the stored weights can see a series built wrongly from right weights: the profit, the cost, "
    "the funding, the twins and the tested series. It cannot see wrong weights. The path from a signal to a weight is "
    "covered elsewhere, by the replay of the first and last declared cell of each signal in brief 35 and by the "
    "defect hunt before a new module scans, and not by this command."
)
NOTE_OUTSIDE = (
    "The cells of M1 and the single-coin cells of C1m are outside this command and in no rebuild brief. Their series "
    "are an open identity check, owed before a later module only if it reuses the code that built them."
)
NOTE_SALE_TAIL = (
    "The count exitAboveHeld is a case of the engine and not an error: on such a day two tranches held the coin with "
    "opposite signs, so more notional left the book than its net weight shows. The two keys finalExposureADay and "
    "finalSharpePerUnitMoveAnnual of a row together give the day-to-day spread of that line's stored series, which is "
    "not a figure of its return."
)


def _run_id(out_root: Path) -> str:
    return sx._run_dir(out_root).name


def _command(
    out_root: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    *,
    record: dict[str, Any] | None = None,
    report: Path | None = None,
) -> tuple[int, str, str, Path]:
    payload = {"study": STUDY, "runId": _run_id(out_root)} if record is None else record
    scan_json = tmp_path / "scan.json"
    scan_json.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    target = report if report is not None else tmp_path / "rebuild.json"
    code = rb.main(["--out-root", str(out_root), "--scan-json", str(scan_json), "--report", str(target)])
    captured = capsys.readouterr()
    return code, captured.out, captured.err, target


def _collect(out_root: Path) -> tuple[list[dict[str, Any]], dict[str, int], dict[str, Any]]:
    market, run_dir, series_of, cells, judged = c2.load_run(out_root, STUDY, _run_id(out_root))
    return rb.collect(market, run_dir, series_of, cells, judged, STUDY)


def _line_ids() -> list[str]:
    """The record id of each planted cell, each followed by the id of its delay arm."""
    return [
        book.cell_id(sx.CELL_UP),
        book.cell_id(sx.ARM_UP),
        book.cell_id(sx.CELL_DOWN),
        book.cell_id(sx.ARM_DOWN),
    ]


def _refused(code: int, out: str, err: str) -> None:
    assert code == 2 and out == ""
    assert err.startswith("book rebuild refused: ") and err.count("\n") == 1 and err.endswith("\n")


# 1. The second build against the engine, on the planted run


def test_the_command_writes_a_report_with_mode_600_and_prints_the_path_and_one_line(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err, report = _command(root, tmp_path, capsys)

    assert code == 0 and err == ""
    assert out == f"{report}\nbook rebuild written\n"
    assert stat.S_IMODE(report.stat().st_mode) == 0o600
    text = report.read_text(encoding="utf-8")
    payload = json.loads(text)
    assert text.startswith('{\n  "mark": "SANDBOX, exploration, no claim"') and text.endswith("}\n")
    assert list(payload) == REPORT_KEYS
    assert payload["study"] == STUDY and payload["runId"] == _run_id(root)
    assert list(payload["skippedLines"]) == list(rb.SKIP_REASONS)
    assert payload["skippedLines"] == dict.fromkeys(rb.SKIP_REASONS, 0)
    # Two cells, each with its delay arm: four lines, a cell and then its arm.
    assert payload["lines"] == 4 == len(payload["rows"])
    assert sorted(row["line"] for row in payload["rows"]) == sorted(_line_ids())
    assert [row["delay"] for row in payload["rows"]] == [0, 1, 0, 1]
    assert list(payload["summary"]) == SUMMARY_KEYS
    assert sorted(path.name for path in tmp_path.iterdir()) == ["out", "rebuild.json", "scan.json"]


def test_the_second_build_agrees_with_the_engine_where_the_engine_is_right(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, _, report = _command(root, tmp_path, capsys)

    rows = json.loads(report.read_text(encoding="utf-8"))["rows"]
    assert code == 0 and len(rows) == 4
    for row in rows:
        assert list(row) == ["line", "delay", *COMPARE_KEYS]
        for key in DIFF_KEYS:
            assert row[key] is None or row[key] <= 1e-9
        # The funding file of the planted run holds the own book of each delay-0 line.
        assert row["delay"] == 1 or row["maxAbsDiffCoinFunding"] is not None
        assert row["tradedMismatch"] == 0 and row["weightWithoutBar"] == 0 and row["exitBelowHeld"] == 0
        # The planted panel has every coin listed on every day, so no position is sold for a missing bar.
        assert row["heldFinal"] == 0 and row["heldInside"] == 0
        assert row["finalExposureADay"] == 0.0 and row["insideMeanShift"] == 0.0
    summary = json.loads(report.read_text(encoding="utf-8"))["summary"]
    assert all(summary[key]["rowsAbove"] == 0 for key in DIFF_KEYS)
    assert summary["linesWithHeldFinal"] == 0 and summary["linesWithHeldInside"] == 0


def test_on_the_planted_run_the_panel_sale_is_empty_and_the_panel_ends_at_the_last_day_of_the_fixture(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, _, report = _command(root, tmp_path, capsys)

    sale = json.loads(report.read_text(encoding="utf-8"))["panelSale"]
    assert code == 0 and list(sale) == SALE_KEYS
    # LAST_DAY_NUMBER 20,088 is 2024-12-31 (20,089 * 86,400,000 ms is the explored end, 2025-01-01).
    assert sx.LAST_DAY_NUMBER + 1 == EXPLORE_END_MS // DAY_MS
    assert sale == {
        "salePairs": 0,
        "final": 0,
        "inside": 0,
        "insideHoleDaysMin": None,
        "lastPanelDay": "2024-12-31",
        "insideLatestReopenDay": None,
        "daysFromExploreEnd": 0,
    }


# 2. The second build against engine books on the holey panel


def _holey_funding(panel: book.Panel) -> dict[str, pd.DataFrame]:
    """One funding frame per coin: settlements at 00:00, 08:00 and 16:00 UTC of every day of the panel.

    Settlement s of a coin (s = 3 * day + k for the settlement k = 0, 1, 2 of that day) pays the rate
    2e-5 * (((3 * j + 7 * s) % 12) - 5.5) with j the index of the coin. The remainder is an integer from 0 to 11, so the
    factor is a half integer from -5.5 to 5.5 and the rate is never zero (its size runs from 1e-5 to 1.1e-4) and has
    both signs. Seven is coprime to twelve, so the rate runs through twelve different values along the settlements of a
    coin, and the shift 3 * j makes the coins differ. No random draw.
    """
    times = (panel.days[:, None] + np.arange(3, dtype=np.int64)[None, :] * 8 * HOUR_MS).reshape(-1)
    index = np.arange(times.size, dtype=np.int64)
    return {
        symbol: pd.DataFrame({"time": times, "rate": 2e-5 * (((3 * j + 7 * index) % 12) - 5.5)})
        for j, symbol in enumerate(panel.symbols)
    }


def test_the_second_build_agrees_with_the_engine_on_books_with_tranches_a_delisting_a_late_listing_and_a_gap() -> None:
    panel = _holey_panel()
    frames = _holey_funding(panel)
    prep = x1_cells.prepare_panel(panel, frames)
    cell = book.Cell("ret", 1, 0, "mom", 7, 30, "q5", 0)
    own, twins = book.twin_books(
        panel,
        prep.R,
        prep.last_bar,
        prep.score(cell.signal, cell.L, cell.S),
        prep.rank,
        prep.cost50,
        prep.rate_open,
        prep.rate_intraday,
        cell=cell,
    )
    engine = book.build_series(own, twins)
    start = engine.start
    inputs = rb.make_inputs(panel.days, panel.symbols, panel.open, panel.close, prep.cost50, frames)

    def terms_of(one: Any) -> core.BookTerms:
        # The stored rows of a book begin on the day before the series: what the book held before is not stored.
        weight = np.zeros_like(one.W)
        traded = np.zeros_like(one.traded)
        weight[start - 1 :] = one.W[start - 1 :]
        traded[start - 1 :] = one.traded[start - 1 :]
        return core.book_terms(weight, traded, inputs.panel, inputs.cost, inputs.open_rate, inputs.day_rate, 0, start)

    own_terms = terms_of(own)
    twin_terms = [terms_of(one) for one in twins]

    assert len(twins) == 3 and 0 < start < HOLEY_GAP - 1
    # The cost of the own book is the cost of the engine, day by day, with the exits of the delisted and gapped coin.
    assert own.cost[start:].sum() > 0
    np.testing.assert_allclose(own_terms.cost[start:], own.cost[start:], rtol=0, atol=1e-12)
    for terms in (own_terms, *twin_terms):
        assert terms.counts["tradedMismatch"] == 0
        assert terms.counts["weightWithoutBar"] == 0
        assert terms.counts["exitBelowHeld"] == 0
    # The own book holds the delisted coin as a long on its last bar and the gapped coin as a short before its hole.
    sale = core.sale_terms(own_terms, twin_terms, inputs.panel, inputs.open_, inputs.close, start)
    assert own.W[HOLEY_LAST_BAR, HOLEY_DELISTED] > 0.0 and own.W[HOLEY_GAP - 1, HOLEY_GAPPED] < 0.0
    assert sale.held_final >= 1 and sale.held_inside >= 1
    # The hand count of the panel: the delisted coin 3 has its last bar on day 199 (a final sale), the gapped coin 7 has
    # no bar on day 125 (an inside sale on day 124 that returns on day 126, a hole of 126 - 124 - 1 = 1 day), the late
    # coin 10 is only listed late. Day 299 is the last day of the panel and is never a sale day. Day 0 is 2023-01-01
    # (19,358), so day 299 is 2023-10-27 (day of the year 300, 273 days to 1 October) and day 126 is 2023-05-07
    # (day of the year 127, 120 days to 1 May).
    assert rb.panel_sale(inputs) == {
        "salePairs": 2,
        "final": 1,
        "inside": 1,
        "insideHoleDaysMin": 1,
        "lastPanelDay": "2023-10-27",
        "insideLatestReopenDay": "2023-05-07",
        "daysFromExploreEnd": 0,
    }
    rb.check_sealed_span(inputs)

    # The funding rows the command lays on the grid are those the engine lays (one settlement a slot, so the sums are
    # the rates themselves).
    np.testing.assert_allclose(inputs.open_rate, prep.rate_open, rtol=0, atol=1e-15)
    np.testing.assert_allclose(inputs.day_rate, prep.rate_intraday, rtol=0, atol=1e-15)
    # Anchors worked by hand from the rule of `_holey_funding`. Coin 3 on day 200 at 00:00 is settlement s = 3 * 200 =
    # 600 and (3 * 3 + 7 * 600) % 12 = 4209 % 12 = 9 (12 * 350 = 4200), so the rate is 2e-5 * (9 - 5.5) = 7e-5. Coin 7
    # on day 125 at 00:00 is s = 375 and (3 * 7 + 7 * 375) % 12 = 2646 % 12 = 6 (12 * 220 = 2640), so the rate is
    # 2e-5 * (6 - 5.5) = 1e-5.
    # These are the days after the two sale days (day 199 for the delisted coin 3, day 124 for the gapped coin 7), and
    # the coins are the sold ones, so the settlement on the sold notional is really exercised.
    assert HOLEY_LAST_BAR == 199 and HOLEY_GAP - 1 == 124 and HOLEY_DELISTED == 3 and HOLEY_GAPPED == 7
    assert inputs.open_rate[HOLEY_LAST_BAR + 1, HOLEY_DELISTED] == pytest.approx(7e-5, abs=1e-15)
    assert inputs.open_rate[HOLEY_GAP, HOLEY_GAPPED] == pytest.approx(1e-5, abs=1e-15)
    assert (
        inputs.open_rate[HOLEY_LAST_BAR + 1, HOLEY_DELISTED] != 0.0 and inputs.open_rate[HOLEY_GAP, HOLEY_GAPPED] != 0.0
    )
    # The book holds the sold coin on both sale days, so the comparison is not empty there. The sold notional is the
    # weight times close / open (the return of a sale day is close / open - 1), and the settlement of the next open is
    # charged on it: rate * W * close / open.
    sale_day, sold = (HOLEY_LAST_BAR, HOLEY_DELISTED), (HOLEY_GAP - 1, HOLEY_GAPPED)
    assert own.W[sale_day] != 0.0 and own.W[sold] != 0.0
    for (day, coin), rate in ((sale_day, 7e-5), (sold, 1e-5)):
        notional = own.W[day, coin] * panel.close[day, coin] / panel.open[day, coin]
        assert own_terms.end_notional[day, coin] == pytest.approx(notional, abs=1e-15)
        assert own_terms.coin_funding[day + 1, coin] == pytest.approx(rate * notional, abs=1e-15)
        assert own_terms.coin_funding[day + 1, coin] != 0.0

    # The whole series of the second build against the engine's, day by day, with funding and four books (the own book
    # and three twins, each of seven tranches): gross, cost, funding, net, tested gross and tested net. The engine is
    # the oracle here on purpose, this is the test that the two builds agree on sale days, with funding and with more
    # than one tranche. Both series run from `start` to the last day of the panel.
    line = core.line_series(own_terms, twin_terms, start)
    assert len(line.net) == len(panel.days) - start
    assert engine.tested_net is not None and engine.tested_gross is not None
    assert line.tested_net is not None and line.tested_gross is not None
    # The funding of the own book is not zero, so a series that dropped it would fail below.
    assert np.abs(engine.funding).max() > 1e-7
    for name in ("gross", "cost", "funding", "net", "tested_gross", "tested_net"):
        np.testing.assert_allclose(getattr(line, name), getattr(engine, name), rtol=0, atol=1e-12, err_msg=name)


# 3. A stored column moved, a stored traded notional doubled


def test_a_stored_gross_moved_by_1e_6_is_seen_in_the_gross_of_that_line_and_of_no_other(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = rb.StoredRows.daily
    target = book.cell_id(sx.CELL_UP)

    def daily(self: rb.StoredRows, record_id: str, tested: bool) -> dict[str, np.ndarray]:
        out = real(self, record_id, tested)
        if record_id == target:
            out = dict(out)
            # Only the stored gross is moved. The stored net and tested net stay as the scan reads them: the command
            # refuses a line whose stored net is not the scan's series, so moving the net as well would end the run
            # before the comparison (the refusal has its own test below).
            values = out["gross"].copy()
            values[10] += 1e-6
            out["gross"] = values
        return out

    monkeypatch.setattr(rb.StoredRows, "daily", daily)

    rows, _, _ = _collect(root)

    assert len(rows) == 4
    for row in rows:
        if row["line"] == target:
            # Stored is the rebuild plus 1e-6 on day 10, so rebuilt less stored is -1e-6 there and its absolute value
            # is 1e-6 in the gross. The net, cost, funding and the tested columns are not moved.
            assert row["maxAbsDiffGross"] == pytest.approx(1e-6, abs=1e-10)
            assert row["twins"] > 0
            for key in (
                "maxAbsDiffNet",
                "maxAbsDiffCost",
                "maxAbsDiffFunding",
                "maxAbsDiffTestedGross",
                "maxAbsDiffTestedNet",
            ):
                assert row[key] <= 1e-9
        else:
            assert row["maxAbsDiffGross"] <= 1e-9 and row["maxAbsDiffNet"] <= 1e-9


def test_a_stored_net_that_is_not_the_scans_series_is_refused_and_no_report_is_written(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = rb.StoredRows.daily
    target = book.cell_id(sx.CELL_UP)

    def daily(self: rb.StoredRows, record_id: str, tested: bool) -> dict[str, np.ndarray]:
        out = real(self, record_id, tested)
        if record_id == target:
            out = dict(out)
            # The stored net moves by 1e-6 on day 10 while the scan's own series of the line (read from the stored file
            # by the scan's reader, not through this method) keeps the old value, so the two differ on one day.
            values = out["net"].copy()
            values[10] += 1e-6
            out["net"] = values
        return out

    monkeypatch.setattr(rb.StoredRows, "daily", daily)

    code, out, err, report = _command(root, tmp_path, capsys)

    assert code == 2 and out == ""
    assert err == "book rebuild refused: the scan's series of a line is not the stored column\n"
    assert not report.exists()


def test_a_stored_traded_notional_doubled_on_a_day_that_is_not_a_sale_day_raises_the_count_and_moves_no_series(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_book = rb.StoredRows.book
    real_daily = rb.StoredRows.daily
    target = book.cell_id(sx.CELL_UP)

    def stored_book(self: rb.StoredRows, record_id: str, name: str) -> dict[str, np.ndarray]:
        rows = real_book(self, record_id, name)
        if record_id == target and name == rb.BOOK_CELL:
            first = int(real_daily(self, record_id, False)["day"][0])
            # A row after the first day of the series that traded a clear amount: no coin of the planted panel is ever
            # sold for a missing bar, so it is not a sale day.
            pick = int(np.nonzero((rows["day"] > first) & (rows["traded"] > 1e-6))[0][0])
            traded = rows["traded"].copy()
            traded[pick] *= 2.0
            rows = {**rows, "traded": traded}
        return rows

    monkeypatch.setattr(rb.StoredRows, "book", stored_book)

    rows, _, _ = _collect(root)

    for row in rows:
        # The doubled notional differs from the rebuild trade by the trade itself, which is above 1e-6, on one pair.
        assert row["tradedMismatch"] == (1 if row["line"] == target else 0)
        assert row["weightWithoutBar"] == 0 and row["exitBelowHeld"] == 0 and row["exitAboveHeld"] == 0
        for key in DIFF_KEYS:
            assert row[key] is None or row[key] <= 1e-9


# 5. A delay-1 line, 6. books that are not the expected ones


def test_a_delay_1_line_is_read_with_its_own_book_only_and_its_tested_keys_are_none(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_book = rb.StoredRows.book
    calls: list[tuple[str, str]] = []

    def spy(self: rb.StoredRows, record_id: str, name: str) -> dict[str, np.ndarray]:
        calls.append((record_id, name))
        return real_book(self, record_id, name)

    monkeypatch.setattr(rb.StoredRows, "book", spy)

    rows, _, _ = _collect(root)

    arm_id = book.cell_id(sx.ARM_UP)
    cell_id = book.cell_id(sx.CELL_UP)
    by_line = {row["line"]: row for row in rows}
    assert {name for record_id, name in calls if record_id == arm_id} == {rb.BOOK_CELL}
    arm = by_line[arm_id]
    assert arm["delay"] == 1 and arm["twins"] == 0
    assert arm["maxAbsDiffTestedGross"] is None and arm["maxAbsDiffTestedNet"] is None
    assert arm["meanDiffTestedNet"] is None
    assert arm["maxAbsDiffNet"] <= 1e-9
    own = by_line[cell_id]
    assert own["delay"] == 0 and own["twins"] == len(book.stale_lags(sx.CELL_UP))
    assert own["maxAbsDiffTestedGross"] is not None and own["maxAbsDiffTestedNet"] is not None
    assert own["meanDiffTestedNet"] is not None
    assert {name for record_id, name in calls if record_id == cell_id} == {
        rb.BOOK_CELL,
        *(f"twin-{lag}" for lag in book.stale_lags(sx.CELL_UP)),
    }


def test_a_line_whose_stored_books_are_not_the_expected_ones_is_refused_and_no_report_is_written(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = rb.StoredRows.book_names
    target = book.cell_id(sx.CELL_UP)

    def names(self: rb.StoredRows, record_id: str) -> tuple[str, ...]:
        found = real(self, record_id)
        return tuple(sorted((*found, "twin-9999"))) if record_id == target else found

    monkeypatch.setattr(rb.StoredRows, "book_names", names)

    code, out, err, report = _command(root, tmp_path, capsys)

    assert code == 2 and out == ""
    assert err == "book rebuild refused: the books of a line are not the ones its study expects\n"
    assert not report.exists()


def test_a_line_that_is_not_a_book_line_or_has_no_row_or_is_no_trial_is_counted_under_its_reason(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    market, run_dir, series_of, cells, judged = c2.load_run(root, STUDY, _run_id(root))
    up, down = book.cell_id(sx.CELL_UP), book.cell_id(sx.CELL_DOWN)
    lines, expected_books = rb.declared_lines(STUDY)

    def run(judged_rows: dict[str, Any], declared: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int]]:
        monkeypatch.setattr(rb, "declared_lines", lambda study: (declared, expected_books))
        rows, skipped, _ = rb.collect(market, run_dir, series_of, cells, judged_rows, STUDY)
        return rows, skipped

    without_row = {key: value for key, value in judged.items() if key != up}
    rows, skipped = run(without_row, lines)
    assert skipped == {**dict.fromkeys(rb.SKIP_REASONS, 0), "no row": 1} and len(rows) == 3

    not_trial = {**judged, down: {**judged[down], "kind": "control"}}
    rows, skipped = run(not_trial, lines)
    assert skipped == {**dict.fromkeys(rb.SKIP_REASONS, 0), "not a trial": 1} and len(rows) == 3

    undeclared = {key: value for key, value in lines.items() if key != up}
    rows, skipped = run(judged, undeclared)
    assert skipped == {**dict.fromkeys(rb.SKIP_REASONS, 0), "not a book line": 1} and len(rows) == 3

    # A single-coin line of C1m has a record id and a series but is no book line of this command.
    single = type("C1mSingleCell", (), {"delay": 0})()
    rows, skipped = run(judged, {**lines, up: single})
    assert skipped == {**dict.fromkeys(rb.SKIP_REASONS, 0), "not a book line": 1} and len(rows) == 3
    assert list(skipped) == list(rb.SKIP_REASONS)


# 7. The text of the report and of the terminal


def test_the_report_text_holds_only_ascii_no_forbidden_word_and_the_seven_notes(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err, report = _command(root, tmp_path, capsys)

    text = report.read_text(encoding="utf-8")
    payload = json.loads(text)
    assert code == 0
    assert text.isascii()
    assert not any(word in text.lower() for word in scan.FORBIDDEN_WORDS)
    assert len(payload["notes"]) == 7 and payload["notes"] == list(rb.NOTES)
    assert payload["notes"][3] == NOTE_WEIGHTS and payload["notes"][4] == NOTE_OUTSIDE
    assert payload["notes"][0].startswith("This command rebuilds, by a second and separately written route")
    assert payload["notes"][6].startswith("This is a check of closed runs.")
    # The terminal holds the path of the report and one line, no figure of the run.
    assert out.splitlines() == [str(report), "book rebuild written"] and err == ""


def test_the_notes_hold_no_forbidden_word_and_no_non_ascii_character() -> None:
    for note in rb.NOTES:
        assert note.isascii()
        assert not any(word in note.lower() for word in scan.FORBIDDEN_WORDS)
    assert rb.MARK == "SANDBOX, exploration, no claim"
    # The note of the sale ends with the two sentences on exitAboveHeld and on the two exposure keys, word for word.
    assert rb.NOTE_SALE.endswith(" " + NOTE_SALE_TAIL)
    assert rb.NOTES[5] is rb.NOTE_SALE


# 8. The source of the command


def test_the_source_of_the_command_names_nothing_of_the_engine_values_it_recomputes_and_draws_nothing() -> None:
    source = Path(rb.__file__).read_text(encoding="utf-8")

    assert not [name for name in NOT_USED_BY_THE_COMMAND if name in source]
    called = {
        getattr(node.func, "attr", getattr(node.func, "id", ""))
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
    }
    assert called & DRAWING_CALLS == set()
    assert source.isascii()
    assert not any(word in source.lower() for word in scan.FORBIDDEN_WORDS)
    assert max(len(line) for line in source.splitlines()) <= 120


# 9. The sealed span


def _small_panel(days: np.ndarray) -> rb.Inputs:
    ones = np.ones((len(days), 1))
    return rb.make_inputs(days, ("AAA",), ones, ones, np.full((len(days), 1), 0.001), {})


def test_a_panel_whose_last_day_is_the_end_of_the_explored_history_is_refused_and_one_day_earlier_is_not() -> None:
    inside = _small_panel(EXPLORE_END_MS - 3 * DAY_MS + np.arange(3, dtype=np.int64) * DAY_MS)
    reaching = _small_panel(EXPLORE_END_MS - 2 * DAY_MS + np.arange(3, dtype=np.int64) * DAY_MS)

    # Open times of the last day: 2024-12-31 for `inside` (plus one day is the explored end, allowed) and 2025-01-01
    # for `reaching` (plus one day is past it).
    assert int(inside.days[-1]) + DAY_MS == EXPLORE_END_MS
    rb.check_sealed_span(inside)
    with pytest.raises(scan.ScanError, match="the panel reaches the sealed span"):
        rb.check_sealed_span(reaching)
    assert rb.panel_sale(reaching)["daysFromExploreEnd"] == 1


def test_the_command_refuses_a_panel_that_reaches_the_sealed_span_before_any_line_is_read(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = c2.load_run

    def shifted(*args: Any) -> Any:
        market, run_dir, series_of, cells, judged = real(*args)
        prepared = market.prepared
        panel = prepared.panel
        days = np.asarray(panel.days, dtype=np.int64)
        days = days - days[-1] + EXPLORE_END_MS
        moved = SimpleNamespace(days=days, symbols=panel.symbols, open=panel.open, close=panel.close)
        fake = SimpleNamespace(
            prepared=SimpleNamespace(panel=moved, cost50=prepared.cost50), funding=market.funding, bars=market.bars
        )
        return fake, run_dir, series_of, cells, judged

    def declared_lines_must_not_run(*args: Any) -> Any:
        raise AssertionError("a line was read")

    monkeypatch.setattr(c2, "load_run", shifted)
    monkeypatch.setattr(rb, "declared_lines", declared_lines_must_not_run)

    code, out, err, report = _command(root, tmp_path, capsys)

    assert code == 2 and out == ""
    assert err == "book rebuild refused: the panel reaches the sealed span\n"
    assert not report.exists()


# The panel, its funding and its sale on hand panels


def test_the_inputs_lay_the_funding_of_a_coin_on_the_grid_and_leave_a_coin_without_a_frame_at_zero() -> None:
    days = BASE + np.arange(3, dtype=np.int64) * DAY_MS
    ones = np.ones((3, 2))
    frame = pd.DataFrame(
        {
            "time": np.array([BASE, BASE + 8 * 3_600_000, BASE + DAY_MS], dtype=np.int64),
            "rate": np.array([0.001, 0.002, 0.004]),
        }
    )

    inputs = rb.make_inputs(days, ("AAA", "BBB"), ones, ones, np.full((3, 2), 0.001), {"AAA": frame})

    # Coin AAA: the settlement at BASE is at the open of day 0 (0.001), the one at 08:00 of day 0 is inside the day
    # (0.002), the one at BASE + 1 day is at the open of day 1 (0.004). Coin BBB has no frame, so no funding row.
    assert inputs.open_rate[:, 0] == pytest.approx([0.001, 0.004, 0.0], abs=1e-15)
    assert inputs.day_rate[:, 0] == pytest.approx([0.002, 0.0, 0.0], abs=1e-15)
    assert not inputs.open_rate[:, 1].any() and not inputs.day_rate[:, 1].any()
    assert inputs.symbols == ("AAA", "BBB") and inputs.days.dtype == np.int64


def test_a_coin_whose_funding_frame_has_no_rows_is_treated_as_a_coin_without_a_frame() -> None:
    days = BASE + np.arange(3, dtype=np.int64) * DAY_MS
    ones = np.ones((3, 3))
    # A frame with no rows has the columns of a frame and the object dtype of an empty column, which is no timestamp
    # array. It must be skipped before the times are read, as a coin without a frame is.
    empty = pd.DataFrame({"time": [], "rate": []})
    bare = pd.DataFrame(columns=["time", "rate"])
    frame = pd.DataFrame({"time": np.array([BASE + DAY_MS], dtype=np.int64), "rate": np.array([0.004])})

    inputs = rb.make_inputs(
        days,
        ("AAA", "BBB", "CCC"),
        ones,
        ones,
        np.full((3, 3), 0.001),
        {
            "AAA": empty,
            "BBB": bare,
            "CCC": frame,
        },
    )

    # Coins AAA and BBB hold no funding row, so their columns are zero. Coin CCC has one, at the open of day 1.
    assert not inputs.open_rate[:, :2].any() and not inputs.day_rate[:, :2].any()
    assert inputs.open_rate[:, 2] == pytest.approx([0.0, 0.004, 0.0], abs=1e-15)
    assert not inputs.day_rate[:, 2].any()


def test_the_name_of_the_single_coin_class_of_c1m_is_one_of_the_names_the_command_leaves_out() -> None:
    # The command matches the single-coin lines of C1m by the name of their class, so a rename of the class must break a
    # test and not turn those lines into book lines unseen.
    assert c1m_declaration.C1mSingleCell.__name__ in rb.NOT_BOOK_LINES
    assert c1m_declaration.C1mSingleCell.__name__ == "C1mSingleCell"


def test_the_inputs_refuse_a_panel_with_a_hole_in_its_days_and_matrices_of_unequal_shape() -> None:
    ones = np.ones((3, 1))
    holey = np.array([BASE, BASE + DAY_MS, BASE + 3 * DAY_MS], dtype=np.int64)
    good = BASE + np.arange(3, dtype=np.int64) * DAY_MS

    with pytest.raises(scan.ScanError, match="one bar a day without a hole"):
        rb.make_inputs(holey, ("AAA",), ones, ones, ones, {})
    with pytest.raises(scan.ScanError, match="do not have one shape"):
        rb.make_inputs(good, ("AAA",), ones, np.ones((2, 1)), ones, {})
    with pytest.raises(scan.ScanError, match="do not have one shape"):
        rb.make_inputs(good, ("AAA", "BBB"), ones, ones, ones, {})


def test_the_sale_of_a_hand_panel_counts_pairs_the_shortest_hole_and_the_dates() -> None:
    # Five days from 2022-01-08 (19,000 days after the epoch, 18,993 is 2022-01-01). Coin AAA has no bar on day 2, so it
    # is sold on day 1 (an inside pair that returns on day 3, a hole of 3 - 1 - 1 = 1 day). Coin BBB has no bar from day
    # 3 on, so it is sold on day 2 (a final pair). The last day (index 4) is 2022-01-12, day 3 is 2022-01-11.
    open_ = np.array([[1.0, 1.0], [1.0, 1.0], [NAN, 1.0], [2.0, NAN], [2.0, NAN]])
    inputs = rb.make_inputs(
        BASE + np.arange(5, dtype=np.int64) * DAY_MS, ("AAA", "BBB"), open_, open_, np.full((5, 2), 0.001), {}
    )

    assert rb.utc_date(BASE) == "2022-01-08"
    assert rb.panel_sale(inputs) == {
        "salePairs": 2,
        "final": 1,
        "inside": 1,
        "insideHoleDaysMin": 1,
        "lastPanelDay": "2022-01-12",
        "insideLatestReopenDay": "2022-01-11",
        "daysFromExploreEnd": 0,
    }


# The comparison on a hand case with both kinds of sale

# Six days, two coins, series from day 2 (start = 2), delay 0, cost of a side 0.01, no funding.
# Coin 0 has bars on days 0, 1, 2 and 5 (open 2, 2, 2, 4), closes 2, 2, 3, 4. Coin 1 has bars on days 0 to 3, open 4,
# closes 4, 4, 4, 2. Returns (ret): coin 0 is 0 on days 0 and 1 (the next open equals this one), on day 2 no bar follows
# so close / open - 1 = 3 / 2 - 1 = 0.5, 0 on day 5 (the last day, 4 / 4 - 1). Coin 1 is 0 on days 0 to 2 (the next open
# is 4) and on day 3 no bar follows so 2 / 4 - 1 = -0.5. Sale pairs: (2, coin 0) returns on day 5, so it is an inside
# pair with a hole of 2 days, and (3, coin 1) is a final pair.
START = 2
S_OPEN = np.array([[2.0, 4.0], [2.0, 4.0], [2.0, 4.0], [NAN, 4.0], [NAN, NAN], [4.0, NAN]])
S_CLOSE = np.array([[2.0, 4.0], [2.0, 4.0], [3.0, 4.0], [NAN, 2.0], [NAN, NAN], [4.0, NAN]])


def _sale_books(traded_of_twin: float = 0.0) -> tuple[core.PanelTerms, core.BookTerms, core.BookTerms]:
    """The own book of the hand case and a twin book of the same weights whose traded notional on (2, coin 1) is given.

    Weights: coin 0 holds 0.5 on days 1 and 2 and is gone on day 3 (sold at the close of day 2), coin 1 holds -0.5 on
    days 1 to 3 and is gone on day 4 (sold at the close of day 3). Traded: the exit of coin 0 on day 2 is its whole held
    notional 0.5 * (1 + 0.5) = 0.75, the exit of coin 1 on day 3 is |-0.5 * (1 - 0.5)| = 0.25, everything else is 0
    (day 1 is the row before the series and is not judged, 0.5 on both coins).
    """
    panel = core.panel_terms(S_OPEN, S_CLOSE)
    weight = np.zeros((6, 2))
    weight[1] = [0.5, -0.5]
    weight[2] = [0.5, -0.5]
    weight[3] = [0.0, -0.5]
    traded = np.zeros((6, 2))
    traded[1] = [0.5, 0.5]
    traded[2] = [0.75, 0.0]
    traded[3] = [0.0, 0.25]
    twin_traded = traded.copy()
    twin_traded[2, 1] = traded_of_twin
    cost = np.full((6, 2), 0.01)
    zero = np.zeros((6, 2))
    own = core.book_terms(weight, traded, panel, cost, zero, zero, 0, START)
    twin = core.book_terms(weight, twin_traded, panel, cost, zero, zero, 0, START)
    return panel, own, twin


def test_the_hand_case_gives_the_series_and_the_sale_the_comparison_reads() -> None:
    panel, own, _ = _sale_books()

    series = core.line_series(own, [], START)
    sale = core.sale_terms(own, [], panel, S_OPEN, S_CLOSE, START)

    # Day 2: gross 0.5 * 0.5 + (-0.5) * 0 = 0.25, cost 0.75 * 0.01 (exit of coin 0 at the rate of day 1) = 0.0075.
    # Day 3: gross (-0.5) * (-0.5) = 0.25, cost 0.25 * 0.01 = 0.0025. Days 4 and 5 hold nothing. No funding.
    assert series.gross == pytest.approx([0.25, 0.25, 0.0, 0.0], abs=1e-15)
    assert series.cost == pytest.approx([0.0075, 0.0025, 0.0, 0.0], abs=1e-15)
    assert series.net == pytest.approx([0.2425, 0.2475, 0.0, 0.0], abs=1e-15)
    assert list(own.counts.values()) == [0, 0, 0, 0]
    # Held at the sale: coin 0 on day 2 is 0.5 * 1.5 = 0.75 (inside), coin 1 on day 3 is -0.5 * 0.5 = -0.25 (final).
    # The gap return of the inside pair is open of day 5 over close of day 2 less 1 = 4 / 3 - 1 = 1 / 3, booked on day
    # 5 as 0.75 / 3 = 0.25, which is the fourth day of the series.
    assert (sale.held_final, sale.held_inside) == (1, 1)
    assert sale.final_abs_tested == pytest.approx(0.25, abs=1e-15)
    assert sale.carry_tested == pytest.approx([0.0, 0.0, 0.0, 0.25], abs=1e-15)


def _stored_of(series: core.LineSeries) -> dict[str, np.ndarray | None]:
    return {
        "gross": series.gross.copy(),
        "cost": series.cost.copy(),
        "funding": series.funding.copy(),
        "net": series.net.copy(),
        "testedGross": None if series.tested_gross is None else series.tested_gross.copy(),
        "testedNet": None if series.tested_net is None else series.tested_net.copy(),
    }


def test_compare_gives_the_differences_the_exposures_and_the_shifts_of_the_hand_case_in_the_order_of_the_brief() -> (
    None
):
    panel, own, _ = _sale_books()
    series = core.line_series(own, [], START)
    sale = core.sale_terms(own, [], panel, S_OPEN, S_CLOSE, START)
    stored = _stored_of(series)
    # Stored is the rebuild plus these moves, so rebuilt less stored is their negative.
    stored["gross"] = series.gross + np.array([0.0, 0.001, 0.0, 0.0])
    stored["cost"] = series.cost + np.array([0.0, 0.0, -0.0005, 0.0])
    stored["funding"] = series.funding + np.array([0.0, 0.0, 0.0, 0.0002])
    stored["net"] = series.net + np.array([0.0, 0.0, 0.0, -0.002])
    funding_grid = own.coin_funding.copy()
    funding_grid[3, 0] += 1e-4

    out = rb.compare(stored, series, sale, funding_grid, [own], START)

    assert list(out) == COMPARE_KEYS
    assert out["days"] == 4 and out["twins"] == 0
    assert out["maxAbsDiffGross"] == pytest.approx(0.001, abs=1e-12)
    assert out["maxAbsDiffCost"] == pytest.approx(0.0005, abs=1e-12)
    assert out["maxAbsDiffFunding"] == pytest.approx(0.0002, abs=1e-12)
    assert out["maxAbsDiffNet"] == pytest.approx(0.002, abs=1e-12)
    assert out["maxAbsDiffTestedGross"] is None and out["maxAbsDiffTestedNet"] is None
    assert out["maxAbsDiffCoinFunding"] == pytest.approx(1e-4, abs=1e-12)
    # Mean of the rebuilt net less mean of the stored net: 0 - (-0.002 / 4) = 0.0005.
    assert out["meanDiffNet"] == pytest.approx(0.0005, abs=1e-12)
    assert out["meanDiffTestedNet"] is None
    rebuilt_net = [0.2425, 0.2475, 0.0, 0.0]
    stored_net = [0.2425, 0.2475, 0.0, -0.002]
    assert out["sharpeDiffAnnual"] == pytest.approx(
        (r4_stats.per_period_sharpe(rebuilt_net) - r4_stats.per_period_sharpe(stored_net)) * ANNUAL, abs=1e-9
    )
    assert [out[key] for key in COUNT_KEYS] == [0, 0, 0, 0]
    assert out["heldFinal"] == 1 and out["heldInside"] == 1
    # Exposure a day: the final pair holds 0.25, over 4 days of the series is 0.0625.
    assert out["finalExposureADay"] == pytest.approx(0.0625, abs=1e-15)
    # Stored net 0.2425, 0.2475, 0, -0.002: mean 0.488 / 4 = 0.122, deviations 0.1205, 0.1255, -0.122, -0.124, squares
    # 0.01452025, 0.01575025, 0.014884, 0.015376 sum to 0.0605305, sample variance 0.0605305 / 3.
    assert out["finalSharpePerUnitMoveAnnual"] == pytest.approx(0.0625 / math.sqrt(0.0605305 / 3) * ANNUAL, abs=1e-9)
    # The inside carry of 0.25 on the last day of the series: mean 0.25 / 4 = 0.0625.
    assert out["insideMeanShift"] == pytest.approx(0.0625, abs=1e-15)
    assert out["insideSharpeShiftAnnual"] == pytest.approx(
        (r4_stats.per_period_sharpe([0.2425, 0.2475, 0.0, 0.248]) - r4_stats.per_period_sharpe(stored_net)) * ANNUAL,
        abs=1e-9,
    )
    for key, value in out.items():
        assert value is None or type(value) in (int, float), key


def test_compare_of_a_line_with_a_twin_reads_the_tested_columns_and_adds_the_counts_of_every_book() -> None:
    panel, own, twin = _sale_books(traded_of_twin=0.5)
    series = core.line_series(own, [twin], START)
    sale = core.sale_terms(own, [twin], panel, S_OPEN, S_CLOSE, START)
    stored = _stored_of(series)

    out = rb.compare(stored, series, sale, None, [own, twin], START)

    # The twin holds the same weights as the cell, so the tested gross is 0 on every day and the tested net is minus the
    # cell's cost: -0.0075, -0.0025, 0, 0. The twin traded 0.5 on (2, coin 1) where the weights ask for 0 (a pair that
    # is no sale day), so its traded count is 1 and the cell's is 0. The tested position at the sales is 0.
    assert out["twins"] == 1
    assert series.tested_net == pytest.approx([-0.0075, -0.0025, 0.0, 0.0], abs=1e-15)
    assert out["maxAbsDiffTestedGross"] == 0.0 and out["maxAbsDiffTestedNet"] == 0.0
    assert out["meanDiffTestedNet"] == 0.0 and out["sharpeDiffAnnual"] == 0.0
    assert out["maxAbsDiffCoinFunding"] is None
    assert out["tradedMismatch"] == 1 and out["weightWithoutBar"] == 0
    assert out["heldFinal"] == 1 and out["heldInside"] == 1
    assert out["finalExposureADay"] == 0.0 and out["finalSharpePerUnitMoveAnnual"] == 0.0
    assert out["insideMeanShift"] == 0.0 and out["insideSharpeShiftAnnual"] == 0.0


def test_compare_gives_none_for_the_exposure_per_deviation_when_the_stored_series_does_not_move() -> None:
    panel = core.panel_terms(S_OPEN, S_CLOSE)
    zero = np.zeros((6, 2))
    flat = core.book_terms(zero, zero, panel, np.full((6, 2), 0.01), zero, zero, 0, START)
    series = core.line_series(flat, [], START)
    sale = core.sale_terms(flat, [], panel, S_OPEN, S_CLOSE, START)

    out = rb.compare(_stored_of(series), series, sale, None, [flat], START)

    assert out["finalSharpePerUnitMoveAnnual"] is None
    assert out["sharpeDiffAnnual"] == 0.0 and out["heldFinal"] == 0 and out["heldInside"] == 0
    assert out["finalExposureADay"] == 0.0 and out["insideSharpeShiftAnnual"] == 0.0


def test_compare_refuses_a_stored_column_of_another_length_twins_that_disagree_and_a_figure_that_is_not_finite() -> (
    None
):
    panel, own, twin = _sale_books()
    series = core.line_series(own, [], START)
    sale = core.sale_terms(own, [], panel, S_OPEN, S_CLOSE, START)
    short = {**_stored_of(series), "net": series.net[:3]}
    with_twin = core.line_series(own, [twin], START)

    with pytest.raises(ValueError, match="do not have one shape"):
        rb.compare(short, series, sale, None, [own], START)
    # The line was built with a twin and the books given hold none, and the other way round.
    with pytest.raises(ValueError, match="disagree"):
        rb.compare(_stored_of(with_twin), with_twin, sale, None, [own], START)
    with pytest.raises(ValueError, match="disagree"):
        rb.compare(_stored_of(series), series, sale, None, [own, twin], START)
    with pytest.raises(ValueError, match="needs its own book"):
        rb.compare(_stored_of(series), series, sale, None, [], START)
    nan_series = core.LineSeries(
        gross=series.gross,
        cost=series.cost,
        funding=series.funding,
        net=series.net * NAN,
        tested_gross=None,
        tested_net=None,
    )
    with pytest.raises(ValueError, match="not finite"):
        rb.compare(_stored_of(series), nan_series, sale, None, [own], START)


# The summary and the report on hand rows


QUIET_ROW: dict[str, Any] = {
    "days": 4,
    "twins": 0,
    "maxAbsDiffGross": 0.0,
    "maxAbsDiffCost": 0.0,
    "maxAbsDiffFunding": 0.0,
    "maxAbsDiffNet": 0.0,
    "maxAbsDiffTestedGross": None,
    "maxAbsDiffTestedNet": None,
    "maxAbsDiffCoinFunding": None,
    "meanDiffNet": 0.0,
    "meanDiffTestedNet": None,
    "sharpeDiffAnnual": 0.0,
    "tradedMismatch": 0,
    "weightWithoutBar": 0,
    "exitBelowHeld": 0,
    "exitAboveHeld": 0,
    "heldFinal": 0,
    "heldInside": 0,
    "finalExposureADay": 0.0,
    "finalSharpePerUnitMoveAnnual": None,
    "insideMeanShift": 0.0,
    "insideSharpeShiftAnnual": 0.0,
}


def _row(line: str, **moved: Any) -> dict[str, Any]:
    """A row of a quiet line (no difference, no count, no sale) with the given keys moved."""
    assert list(QUIET_ROW) == COMPARE_KEYS
    return {"line": line, "delay": 0, **QUIET_ROW, **moved}


def test_summarise_takes_the_largest_and_the_count_above_1e_9_ignoring_none_and_names_no_row() -> None:
    first = _row(
        "first",
        maxAbsDiffGross=2e-9,
        maxAbsDiffNet=5e-10,
        sharpeDiffAnnual=-0.5,
        tradedMismatch=1,
        heldFinal=2,
        finalSharpePerUnitMoveAnnual=0.4,
        insideSharpeShiftAnnual=-0.2,
    )
    second = _row(
        "second",
        maxAbsDiffGross=3e-10,
        maxAbsDiffTestedNet=4e-9,
        sharpeDiffAnnual=0.3,
        tradedMismatch=2,
        exitAboveHeld=1,
        heldInside=1,
        insideSharpeShiftAnnual=0.1,
    )

    out = rb.summarise([first, second])

    assert list(out) == SUMMARY_KEYS
    # Gross: largest 2e-9, one row above 1e-9. Net: 5e-10 and 0, none above. Tested gross is None on both rows.
    # Tested net holds only the second row's 4e-9, which is above.
    assert out["maxAbsDiffGross"] == {"largest": 2e-9, "rowsAbove": 1}
    assert out["maxAbsDiffNet"] == {"largest": 5e-10, "rowsAbove": 0}
    assert out["maxAbsDiffTestedGross"] == {"largest": None, "rowsAbove": 0}
    assert out["maxAbsDiffTestedNet"] == {"largest": 4e-9, "rowsAbove": 1}
    assert out["largestAbsSharpeDiffAnnual"] == 0.5
    # Counts add: traded 1 + 2, exit above held 0 + 1.
    assert [out[key] for key in COUNT_KEYS] == [3, 0, 0, 1]
    assert out["linesWithHeldFinal"] == 1 and out["linesWithHeldInside"] == 1
    assert out["largestFinalSharpePerUnitMoveAnnual"] == 0.4
    assert out["largestAbsInsideSharpeShiftAnnual"] == 0.2
    assert "first" not in json.dumps(out) and "second" not in json.dumps(out)


def test_summarise_of_no_row_has_every_key_and_no_value() -> None:
    out = rb.summarise([])

    assert list(out) == SUMMARY_KEYS
    assert out["maxAbsDiffGross"] == {"largest": None, "rowsAbove": 0}
    assert out["largestAbsSharpeDiffAnnual"] is None and out["tradedMismatch"] == 0


def test_build_report_has_the_keys_in_order_the_seven_notes_and_the_rows_as_given() -> None:
    skipped = dict.fromkeys(rb.SKIP_REASONS, 0)
    sale = {key: None for key in SALE_KEYS}

    report = rb.build_report("some_study", "some-run", [_row("a"), _row("b")], skipped, sale)

    assert list(report) == REPORT_KEYS
    assert report["mark"] == "SANDBOX, exploration, no claim"
    assert report["study"] == "some_study" and report["runId"] == "some-run"
    assert (
        list(report["skippedLines"])
        == list(rb.SKIP_REASONS)
        == [
            "no row",
            "not a trial",
            "timeframe not loaded",
            "no series",
            "not a book line",
        ]
    )
    assert report["lines"] == 2 and [row["line"] for row in report["rows"]] == ["a", "b"]
    assert report["panelSale"] == sale
    assert len(report["notes"]) == 7 and report["summary"] == rb.summarise(report["rows"])
    assert report["notes"][3] == NOTE_WEIGHTS and report["notes"][4] == NOTE_OUTSIDE


# The refusals and the failures of the command


def test_a_scan_record_without_a_run_id_a_report_inside_the_output_root_and_an_existing_report_are_refused(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err, report = _command(root, tmp_path, capsys, record={"study": STUDY})
    _refused(code, out, err)
    assert not report.exists()

    code, out, err, inside = _command(root, tmp_path, capsys, report=root / "rebuild.json")
    _refused(code, out, err)
    assert not inside.exists()

    existing = tmp_path / "existing.json"
    existing.write_text("kept\n", encoding="utf-8")
    code, out, err, _ = _command(root, tmp_path, capsys, report=existing)
    _refused(code, out, err)
    assert existing.read_text(encoding="utf-8") == "kept\n"


def test_an_error_that_is_not_a_refusal_prints_the_type_of_the_error_and_nothing_of_its_message(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("0.123")

    monkeypatch.setattr(rb, "collect", explode)

    code, out, err, report = _command(root, tmp_path, capsys)

    assert code == 2 and out == ""
    assert err == "book rebuild failed: ValueError\n"
    assert "0.123" not in out + err and "Traceback" not in out + err
    assert not report.exists()


def test_a_difference_between_the_two_builds_is_a_finding_in_the_report_and_not_an_error(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real = rb.StoredRows.daily
    target = book.cell_id(sx.CELL_UP)

    def daily(self: rb.StoredRows, record_id: str, tested: bool) -> dict[str, np.ndarray]:
        out = real(self, record_id, tested)
        if record_id == target:
            out = dict(out)
            values = out["cost"].copy()
            values[5] += 0.01
            out["cost"] = values
        return out

    monkeypatch.setattr(rb.StoredRows, "daily", daily)

    code, out, err, report = _command(root, tmp_path, capsys)

    summary = json.loads(report.read_text(encoding="utf-8"))["summary"]
    assert code == 0 and err == "" and out == f"{report}\nbook rebuild written\n"
    assert summary["maxAbsDiffCost"]["rowsAbove"] == 1
    assert summary["maxAbsDiffCost"]["largest"] == pytest.approx(0.01, abs=1e-9)


def test_the_expected_books_of_a_study_without_a_list_are_refused() -> None:
    for study in ("m1_atlas", "t1_time_series"):
        with pytest.raises(scan.ScanError, match="the study has no list of expected books"):
            rb.declared_lines(study)
    lines, expected_books = rb.declared_lines(STUDY)
    assert book.cell_id(sx.CELL_UP) in lines
    assert rb.BOOK_CELL in expected_books(lines[book.cell_id(sx.CELL_UP)])
    assert c2.TWIN_PREFIX == rb.TWIN_PREFIX and c2.BOOK_CELL == rb.BOOK_CELL


def test_the_stored_rows_of_a_run_hold_the_books_of_a_cell_and_the_own_funding_of_the_planted_run(root: Path) -> None:
    stored = rb.StoredRows(sx._run_dir(root))
    up = book.cell_id(sx.CELL_UP)

    assert stored.book_names(up) == tuple(
        sorted((rb.BOOK_CELL, *(f"twin-{lag}" for lag in book.stale_lags(sx.CELL_UP))))
    )
    assert stored.book_names("no-such-line") == ()
    own = stored.funding_book(up, rb.BOOK_CELL)
    assert own is not None and list(own) == ["day", "symbol", "funding"]
    assert stored.funding_book("no-such-line", rb.BOOK_CELL) is None
    with pytest.raises(scan.ScanError, match="holds no row of a line that is read"):
        stored.daily("no-such-line", False)
    with pytest.raises(scan.ScanError, match="holds no row group of a book that is read"):
        stored.book(up, "twin-9999")
    daily = stored.daily(up, True)
    assert list(daily) == ["day", "gross", "cost", "funding", "net", "testedGross", "testedNet"]
    assert list(stored.daily(book.cell_id(sx.ARM_UP), False)) == ["day", "gross", "cost", "funding", "net"]
