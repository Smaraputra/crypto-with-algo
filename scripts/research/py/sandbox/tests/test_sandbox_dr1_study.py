"""Tests for sandbox.studies.dr1_depth_rank: the study of DR1. SANDBOX, exploration, no claim.

Synthetic data only: bar frames, depth slots and funding rows drawn in memory, and one run through the runner on small
folders built in `tmp_path`. Every seed in this file is a literal from 41200 to 41299, except the config seed of the
registered run, which is the module's own constant (the module refuses any other).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest
import test_sandbox_depth as dt
import test_sandbox_t1_bars as bt

from r4 import stats as r4_stats
from sandbox import EXPLORE_END_MS, causality, depth, dr1_book, runlog, runner, scan, t1_bars
from sandbox.causality import CausalCase
from sandbox.studies import dr1_depth_rank as m

COMMIT = "c" * 40
FIXED_NOW = datetime(2026, 12, 13, 10, 0, 0, tzinfo=UTC)
HOUR = 3_600_000
DAY = 86_400_000
SLOT = 300_000
CELL_IDS = ["dr1-b1-1h", "dr1-b5-1h", "dr1-b1-4h", "dr1-b5-4h"]


# 1. Helpers


def good_config() -> dict[str, Any]:
    return {
        "include_holdout_a": False,
        "include_lockbox": False,
        "seed": m.BOOT_SEED,
        "datasets": [{"id": name, "path": "/nowhere", "kind": "sums"} for name in m.DATASET_IDS],
    }


def context_of(config: dict[str, Any], run_dir: Path) -> runner.Context:
    return runner.Context(
        config=config,
        study="sandbox.studies.dr1_depth_rank",
        commit=COMMIT,
        config_hash="0" * 64,
        datasets=(),
        paths={entry["id"]: Path(entry["path"]) for entry in config["datasets"]},
        include_holdout_a=False,
        include_lockbox=False,
        seed=m.BOOT_SEED,
        run_dir=run_dir,
    )


def bar_frame(first: int, hours: Sequence[int]) -> pd.DataFrame:
    """Hourly bars at `first + h hours`, the open of an hour h is 100 + h."""
    stamps = first + np.array(hours, dtype=np.int64) * HOUR
    base = 100.0 + np.array(hours, dtype=np.float64)
    return pd.DataFrame(
        {"openTime": stamps, "open": base, "high": base + 1.0, "low": base - 1.0, "close": base + 0.5},
    )


def random_frame(rng: np.random.Generator, first: int, n_bars: int) -> pd.DataFrame:
    base = 100.0 + np.cumsum(rng.normal(0.0, 0.5, n_bars))
    close = base + rng.uniform(-0.5, 0.5, n_bars)
    return pd.DataFrame(
        {
            "openTime": first + np.arange(n_bars, dtype=np.int64) * HOUR,
            "open": base,
            "high": np.maximum(base, close) + 0.5,
            "low": np.minimum(base, close) - 0.5,
            "close": close,
        }
    )


def funding_frame(settle_ms: Sequence[int], interval_hours: float = 8.0, rate: float = 0.0001) -> pd.DataFrame:
    """Funding rows as `t1_bars.load_funding_rows` gives them, each one millisecond past its hour."""
    stamps = np.array(settle_ms, dtype=np.int64) + 1
    return pd.DataFrame(
        {"time": stamps, "rate": np.full(stamps.size, rate), "intervalHours": np.full(stamps.size, interval_hours)}
    )


def empty_slots() -> depth.CoinSlots:
    return depth.CoinSlots(
        start=np.empty(0, dtype=np.int64),
        snapshots=np.empty(0, dtype=np.int64),
        value={1: np.empty(0), 5: np.empty(0)},
        kept={1: np.empty(0, dtype=np.int64), 5: np.empty(0, dtype=np.int64)},
    )


def make_synthetic(cut_symbol: str | None = None, silent: bool = False) -> tuple[m.Panel, dict, dict]:
    """Ten coins, 40 days of 1h bars without a gap, one depth slot per 5 minutes, funding every 8 hours.

    With `cut_symbol` that coin's funding rows are removed for five days in the middle. With `silent` no coin has a
    slot, so no reading exists and the book never holds a position.
    """
    rng = np.random.default_rng(41210)
    n_bars = 40 * 24
    n_slots = 40 * 288
    first = m.FIRST_OPEN_MS
    frames: dict[str, pd.DataFrame] = {}
    slots: dict[str, depth.CoinSlots] = {}
    funding: dict[str, pd.DataFrame] = {}
    for symbol in m.COINS:
        close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.003, n_bars)))
        opens = np.concatenate(([100.0], close[:-1]))
        frames[symbol] = pd.DataFrame(
            {
                "openTime": first + np.arange(n_bars, dtype=np.int64) * HOUR,
                "open": opens,
                "high": np.maximum(opens, close) * 1.001,
                "low": np.minimum(opens, close) * 0.999,
                "close": close,
            }
        )
        start = first + np.arange(n_slots, dtype=np.int64) * SLOT
        ones = np.ones(n_slots, dtype=np.int64)
        values = {1: rng.uniform(-1.0, 1.0, n_slots), 5: rng.uniform(-1.0, 1.0, n_slots)}
        slots[symbol] = (
            empty_slots()
            if silent
            else depth.CoinSlots(start=start, snapshots=ones, value=values, kept={1: ones, 5: ones})
        )
        settle = first - 8 * HOUR + np.arange(n_bars // 8 + 4, dtype=np.int64) * 8 * HOUR
        rows = funding_frame(settle.tolist())
        rows["rate"] = rng.normal(0.0, 0.0001, len(rows))
        if symbol == cut_symbol:
            keep = (rows["time"] < first + 18 * DAY) | (rows["time"] >= first + 23 * DAY)
            rows = rows[keep].reset_index(drop=True)
        funding[symbol] = rows
    panel = m.build_panel(frames, HOUR, first, first + n_bars * HOUR)
    return panel, slots, funding


def scored(low: float, high: float) -> m.Scored:
    return m.Scored(point=0.0, low=low, high=high, draws=np.empty(0))


# 2. Constants, config and plan


def test_constants_and_span_identities() -> None:
    assert m.END_MS == EXPLORE_END_MS - 86_400_000
    assert m.END_MS - m.FIRST_OPEN_MS == 730 * 86_400_000
    assert len(m.COINS) == 10
    assert list(m.COINS) == sorted(m.COINS)
    assert [cell[0] for cell in m.CELLS] == CELL_IDS
    assert [(cell[1], cell[2]) for cell in m.CELLS] == [(1, "1h"), (5, "1h"), (1, "4h"), (5, "4h")]
    assert m.STUDY_ID == "dr1-depth-rank"
    assert m.DATASET_IDS == ("um-1h", "um-funding", "research-p3c", "um-bookdepth")
    assert m.BOOT_SEED == 20270231
    assert (m.RESAMPLES, m.MEAN_BLOCK, m.ALPHA) == (10_000, 20.0, 0.0125)
    assert (m.MAX_UNCOVERED_SHARE, m.MIN_DAYS, m.MAX_HELD_SHARE) == (0.01, 600, 0.05)


def test_plan_gives_four_trial_records(tmp_path: Path) -> None:
    planned = m.plan(context_of(good_config(), tmp_path))
    runner.validate_plan(planned)
    assert [item.record_id for item in planned] == CELL_IDS
    assert [item.horizon for item in planned] == ["1h", "1h", "4h-8h", "4h-8h"]
    for item in planned:
        assert item.kind == "trial"
        assert item.universe == "signal-10"
        assert item.span == (m.FIRST_OPEN_MS, m.END_MS)
        assert item.input == "order-book-quotes"
        assert item.target == "relative-rank"
        assert item.configurations == 1


def test_parse_config_accepts_the_good_config() -> None:
    assert m.parse_config(good_config()) is None


def test_parse_config_refuses_bad_configs() -> None:
    def changed(**changes: Any) -> dict[str, Any]:
        config = good_config()
        config.update(changes)
        return config

    without_datasets = good_config()
    del without_datasets["datasets"]
    two_of_one = good_config()
    two_of_one["datasets"] = [dict(two_of_one["datasets"][0]) for _ in range(4)]
    extra_dataset = good_config()
    extra_dataset["datasets"].append({"id": "um-1d", "path": "/nowhere", "kind": "sums"})
    wrong_id = good_config()
    wrong_id["datasets"][3]["id"] = "um-1d"
    bad = [
        "not a dict",
        changed(workers=2),
        without_datasets,
        changed(include_holdout_a=True),
        changed(include_lockbox=True),
        changed(include_holdout_a=0),
        changed(include_lockbox=None),
        changed(seed=41215),
        changed(seed=True),
        changed(seed=float(m.BOOT_SEED)),
        changed(datasets="um-1h"),
        two_of_one,
        extra_dataset,
        wrong_id,
    ]
    for config in bad:
        with pytest.raises(ValueError):
            m.parse_config(config)


# 3. The panel


def test_build_panel_grid_and_missing_bar() -> None:
    first = m.FIRST_OPEN_MS
    frames = {"A": bar_frame(first, [-2, -1, 0, 1, 2, 4, 5, 6, 7, 8, 9, 10, 11])}
    panel = m.build_panel(frames, HOUR, first, first + 10 * HOUR)
    assert panel.open_ms.tolist() == [first + t * HOUR for t in range(10)]
    assert panel.opens.shape == (10, 1)
    expected = [100.0 + t for t in range(10)]
    expected[3] = math.nan
    np.testing.assert_array_equal(panel.opens[:, 0], np.array(expected))
    assert panel.closes[0, 0] == 100.5
    assert math.isnan(panel.closes[3, 0])
    assert panel.missing == {"A": 1}
    assert panel.bad_bars == {"A": 0}


def test_build_panel_leaves_out_bars_before_the_span_and_closing_after_it() -> None:
    first = m.FIRST_OPEN_MS
    frames = {"A": bar_frame(first, [-2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])}
    panel = m.build_panel(frames, HOUR, first, first + 10 * HOUR)
    # The bar of hour 9 closes exactly at the end and stays, the bars of hours 10 and 11 close after it.
    np.testing.assert_array_equal(panel.opens[:, 0], 100.0 + np.arange(10))
    assert panel.missing == {"A": 0}
    # An off-grid bar outside the span is not a bar of the span and raises nothing.
    outside = bar_frame(first, [-2, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
    outside.loc[0, "openTime"] = first - 1_800_000
    assert m.build_panel({"A": outside}, HOUR, first, first + 10 * HOUR).missing == {"A": 0}


def test_build_panel_marks_bad_bars_as_missing_and_counts_them() -> None:
    first = m.FIRST_OPEN_MS
    frame = bar_frame(first, list(range(10)))
    frame.loc[2, "high"] = 50.0  # a high below the low
    frame.loc[4, "open"] = -5.0  # a price that is not above zero
    panel = m.build_panel({"B": frame, "A": bar_frame(first, list(range(10)))}, HOUR, first, first + 10 * HOUR)
    assert panel.symbols == ("B", "A")
    assert math.isnan(panel.opens[2, 0]) and math.isnan(panel.closes[2, 0])
    assert math.isnan(panel.opens[4, 0]) and math.isnan(panel.closes[4, 0])
    assert not np.isnan(panel.opens[:, 1]).any()
    assert panel.bad_bars == {"B": 2, "A": 0}
    assert panel.missing == {"B": 0, "A": 0}
    assert t1_bars.bad_range_mask(frame).sum() == 2


def test_build_panel_refuses_off_grid_and_duplicate_bars_and_bad_spans() -> None:
    first = m.FIRST_OPEN_MS
    off = bar_frame(first, list(range(10)))
    off.loc[3, "openTime"] += 1
    with pytest.raises(ValueError, match="off the grid"):
        m.build_panel({"A": off}, HOUR, first, first + 10 * HOUR)
    twice = bar_frame(first, [0, 1, 2, 2, 3])
    with pytest.raises(ValueError, match="share an open time"):
        m.build_panel({"A": twice}, HOUR, first, first + 10 * HOUR)
    with pytest.raises(ValueError):
        m.build_panel({"A": bar_frame(first, [0])}, HOUR, first, first + 10 * HOUR + 1)
    with pytest.raises(ValueError):
        m.build_panel({"A": bar_frame(first, [0])}, HOUR, first, first)
    with pytest.raises(ValueError):
        m.build_panel({}, HOUR, first, first + 10 * HOUR)


def test_build_panel_on_the_registered_span_has_the_expected_grid() -> None:
    first = m.FIRST_OPEN_MS
    panel_1h = m.build_panel({"A": bar_frame(first, [0, 1])}, HOUR)
    panel_4h = m.build_panel({"A": bar_frame(first, [0, 4])}, 4 * HOUR)
    assert panel_1h.open_ms.size == 730 * 24
    assert panel_4h.open_ms.size == 730 * 6
    assert int(panel_1h.open_ms[-1]) + HOUR == m.END_MS
    assert int(panel_4h.open_ms[-1]) + 4 * HOUR == m.END_MS
    assert panel_1h.missing == {"A": 730 * 24 - 2}


def test_bar_counts_spanned_is_the_divisor_of_m_in_the_book() -> None:
    first = m.FIRST_OPEN_MS
    torn = bar_frame(first, list(range(10)))
    torn.loc[3, "high"] = 50.0  # a high below the low: treated as missing
    torn.loc[9, "high"] = 50.0  # the last bar is torn too, so the coin's last bar is hour 8
    frames = {
        "A": bar_frame(first, list(range(10))),  # every bar
        "B": bar_frame(first, [1, 2, 4, 5, 8]),  # starts late, a gap of one, a gap of two, ends early
        "C": torn,
        "D": bar_frame(first, [-3]),  # no bar in the span
    }
    panel = m.build_panel(frames, HOUR, first, first + 10 * HOUR)
    records = m.bar_counts(panel, "1h", {"A": 0, "B": 1, "C": 2, "D": 3})
    base = {"timeframe": "1h", "grid": 10}
    assert records == [
        {**base, "symbol": "A", "bars": 10, "torn": 0, "without": 0, "spanned": 10, "droppedFlatWholeFrame": 0},
        {**base, "symbol": "B", "bars": 5, "torn": 0, "without": 5, "spanned": 8, "droppedFlatWholeFrame": 1},
        {**base, "symbol": "C", "bars": 8, "torn": 2, "without": 2, "spanned": 9, "droppedFlatWholeFrame": 2},
        {**base, "symbol": "D", "bars": 0, "torn": 0, "without": 10, "spanned": 0, "droppedFlatWholeFrame": 3},
    ]
    # Each coin's spanned figure is the sum of the bars its returns span in the book's own bar returns.
    _, span, _ = dr1_book._bar_returns(panel.opens, panel.closes, np.isfinite(panel.opens))
    for column, record in enumerate(records):
        assert record["spanned"] == math.fsum(span[:, column].tolist()), record["symbol"]
        assert record["without"] == record["grid"] - record["bars"]


# 4. Coverage by funding data


def _coverage_case(rng: np.random.Generator) -> int:
    """One random case with no missing bar: the uncovered days equal the union of `scan._gap_days` over the kinds."""
    first = m.FIRST_OPEN_MS
    n_bars = 12 * 24
    symbols = ("A", "B", "C")
    frames = {symbol: random_frame(rng, first, n_bars) for symbol in symbols}
    panel = m.build_panel(frames, HOUR, first, first + n_bars * HOUR)
    weights = rng.choice([0.0, 0.0, 0.05, -0.05], size=(n_bars, len(symbols)))
    funding: dict[str, pd.DataFrame] = {}
    for symbol in symbols:
        settle = first + np.arange(-1, n_bars // 8 + 3, dtype=np.int64) * 8 * HOUR
        kept = settle[rng.random(settle.size) > 0.12]
        if kept.size < 2:
            kept = settle
        funding[symbol] = funding_frame(kept.tolist())
    found = m.coverage(panel, weights, funding)
    uncovered_days = 0
    for column, symbol in enumerate(symbols):
        bar_open = panel.open_ms
        bar_close = bar_open + HOUR
        held = weights[:, column] != 0.0
        gaps = scan.funding_gaps(funding[symbol], int(bar_open[0]), int(bar_close[-1]))
        by_kind = scan._gap_days(gaps, bar_open, bar_close, held)
        expected = np.unique(np.concatenate(list(by_kind.values())))
        np.testing.assert_array_equal(found.uncovered[symbol], expected)
        np.testing.assert_array_equal(found.held[symbol], scan._held_days(bar_open, held))
        assert found.gaps[symbol] == gaps
        uncovered_days += int(expected.size)
    assert found.uncovered_count == uncovered_days
    assert found.held_count == sum(int(days.size) for days in found.held.values())
    return uncovered_days


def test_coverage_equals_scan_gap_days_on_random_cases() -> None:
    cases = (
        np.random.default_rng(41201),
        np.random.default_rng(41202),
        np.random.default_rng(41203),
        np.random.default_rng(41204),
        np.random.default_rng(41205),
    )
    assert sum(_coverage_case(rng) for rng in cases) > 0


def test_coverage_counts_the_bars_a_coin_waits_through() -> None:
    first = m.FIRST_OPEN_MS
    frames = {
        "A": bar_frame(first, [0, 1, 2, 3, 4, 6, 7, 8, 9, 10, 11]),  # no bar at hour 5
        "B": bar_frame(first, list(range(12))),
    }
    panel = m.build_panel(frames, HOUR, first, first + 12 * HOUR)
    assert panel.missing == {"A": 1, "B": 0}
    weights = np.zeros(panel.opens.shape)
    weights[4, 0] = 0.1  # coin A held at the open of hour 4, its next bar opens at hour 6
    # Hourly settlements except hour 5, each with a stated interval of 1.5 hours: one gap of kind a, [5.5 h, 6 h).
    hours = [0, 1, 2, 3, 4, *range(6, 21)]
    funding = {symbol: funding_frame([first + h * HOUR for h in hours], interval_hours=1.5) for symbol in ("A", "B")}
    found = m.coverage(panel, weights, funding)
    assert [(gap.kind, gap.first, gap.last) for gap in found.gaps["A"]] == [
        ("a", first + 5 * HOUR + HOUR // 2, first + 6 * HOUR - 1)
    ]
    np.testing.assert_array_equal(found.held["A"], [first])
    np.testing.assert_array_equal(found.uncovered["A"], [first])
    assert found.uncovered["B"].size == 0 and found.held["B"].size == 0
    assert found.share == 1.0
    # The bar's own (open, close] does not meet the gap, so the rule of a coin that never waits finds nothing.
    bar_open = panel.open_ms[np.isfinite(panel.opens[:, 0])]
    held_bars = weights[np.isfinite(panel.opens[:, 0]), 0] != 0.0
    classical = scan._gap_days(found.gaps["A"], bar_open, bar_open + HOUR, held_bars)
    assert all(days.size == 0 for days in classical.values())


def test_coverage_share_is_zero_when_nothing_is_held() -> None:
    first = m.FIRST_OPEN_MS
    panel = m.build_panel({"A": bar_frame(first, list(range(6)))}, HOUR, first, first + 6 * HOUR)
    found = m.coverage(panel, np.zeros(panel.opens.shape), {"A": funding_frame([first - 8 * HOUR])})
    assert found.share == 0.0
    with pytest.raises(ValueError):
        m.coverage(panel, np.zeros((3, 3)), {"A": funding_frame([first])})


# 5. The outcome


def test_cell_outcome_table() -> None:
    pos, neg, span = scored(0.1, 0.3), scored(-0.3, -0.1), scored(-0.1, 0.1)
    assert m.cell_outcome(0.0, 700, 0.0, pos, pos) == "PASS"
    assert m.cell_outcome(0.0, 700, 0.0, neg, pos) == "AGAINST"
    assert m.cell_outcome(0.0, 700, 0.0, neg, neg) == "AGAINST"
    assert m.cell_outcome(0.0, 700, 0.0, span, span) == "UNRESOLVED"
    assert m.cell_outcome(0.0, 700, 0.0, span, pos) == "UNRESOLVED"
    assert m.cell_outcome(0.0, 700, 0.0, pos, neg) == "UNRESOLVED"


def test_cell_outcome_not_readable_comes_first() -> None:
    pos, neg = scored(0.1, 0.3), scored(-0.3, -0.1)
    assert m.cell_outcome(0.0101, 700, 0.0, pos, pos) == "NOT READABLE"
    assert m.cell_outcome(0.0, 599, 0.0, pos, pos) == "NOT READABLE"
    assert m.cell_outcome(0.0, 700, 0.0501, pos, pos) == "NOT READABLE"
    assert m.cell_outcome(0.5, 10, 1.0, neg, neg) == "NOT READABLE"
    assert m.cell_outcome(0.0, 0, 1.0, scored(math.nan, math.nan), scored(math.nan, math.nan)) == "NOT READABLE"


def test_cell_outcome_edges() -> None:
    pos, neg = scored(0.1, 0.3), scored(-0.3, -0.1)
    # A share of exactly 0.01, exactly 600 days and a held share of exactly 0.05 are readable.
    assert m.cell_outcome(0.01, 600, 0.05, pos, pos) == "PASS"
    assert m.cell_outcome(0.01, 600, 0.05, neg, neg) == "AGAINST"
    # A bound of exactly 0.0 is neither above nor below zero.
    assert m.cell_outcome(0.0, 700, 0.0, scored(0.0, 0.3), pos) == "UNRESOLVED"
    assert m.cell_outcome(0.0, 700, 0.0, pos, scored(0.0, 0.3)) == "UNRESOLVED"
    assert m.cell_outcome(0.0, 700, 0.0, scored(-0.3, 0.0), neg) == "UNRESOLVED"
    # A positive interval of net with an interval of net_free that spans zero is no PASS.
    assert m.cell_outcome(0.0, 700, 0.0, pos, scored(-0.1, 0.3)) == "UNRESOLVED"


# 6. The interval and its draws


def test_score_series_equals_bootstrap_ci_exactly() -> None:
    m._INDEX_CACHE.clear()
    series = (
        np.random.default_rng(41206).normal(0.001, 0.02, 3),
        np.random.default_rng(41207).normal(0.001, 0.02, 50),
        np.random.default_rng(41208).normal(0.001, 0.02, 730),
    )
    for arr in series:
        got = m.score_series(arr, resamples=200, verify_r4=True)
        ref = r4_stats.bootstrap_ci(arr, lambda a: float(np.mean(a)), 200, m.MEAN_BLOCK, m.BOOT_SEED, alpha=m.ALPHA)
        assert (got.point, got.low, got.high) == ref
        assert got.draws.shape == (200,)
        ordered = np.sort(got.draws)
        assert got.low == r4_stats._percentile(ordered, m.ALPHA / 2.0)
        assert got.high == r4_stats._percentile(ordered, 1.0 - m.ALPHA / 2.0)
        assert got.point == float(np.mean(arr))


def test_score_series_at_the_registered_resamples() -> None:
    arr = np.random.default_rng(41212).normal(0.0, 0.01, 30)
    got = m.score_series(arr)
    ref = r4_stats.bootstrap_ci(arr, lambda a: float(np.mean(a)), 10_000, 20.0, m.BOOT_SEED, alpha=0.0125)
    assert (got.point, got.low, got.high) == ref
    assert got.draws.shape == (10_000,)
    # The draws come back in draw order, not sorted.
    assert not np.array_equal(got.draws, np.sort(got.draws))
    assert got.low <= got.point <= got.high


def test_score_series_shares_the_cached_indices_between_series_of_one_length() -> None:
    m._INDEX_CACHE.clear()
    first = np.random.default_rng(41209).normal(0.0, 0.01, 50)
    second = np.random.default_rng(41211).normal(0.0, 0.01, 50)
    m.score_series(first, resamples=200)
    m.score_series(second, resamples=200)
    assert list(m._INDEX_CACHE) == [(50, 200)]
    # The cached path is the sequence that bootstrap_ci draws, so the two series of one length draw alike.
    expected = np.array(
        [float(np.mean(second[i])) for i in m._INDEX_CACHE[(50, 200)]],
    )
    np.testing.assert_array_equal(m.score_series(second, resamples=200, verify_r4=False).draws, expected)


def test_score_series_empty_and_bad_input() -> None:
    empty = m.score_series(np.empty(0))
    assert math.isnan(empty.point) and math.isnan(empty.low) and math.isnan(empty.high)
    assert empty.draws.size == 0
    with pytest.raises(ValueError):
        m.score_series(np.zeros((2, 2)))
    with pytest.raises(ValueError):
        m.score_series([0.1, 0.2], resamples=0)


def test_score_series_raises_when_the_cache_and_r4_disagree(monkeypatch: pytest.MonkeyPatch) -> None:
    m._INDEX_CACHE.clear()
    arr = np.random.default_rng(41213).normal(0.0, 0.01, 20)
    monkeypatch.setattr(r4_stats, "bootstrap_ci", lambda *args, **kwargs: (0.0, 0.0, 0.0))
    with pytest.raises(RuntimeError):
        m.score_series(arr, resamples=200, verify_r4=True)
    assert m.score_series(arr, resamples=200, verify_r4=False).draws.size == 200


# 7. One cell


def test_cell_series_is_what_run_cell_builds_on() -> None:
    panel, slots, funding = make_synthetic()
    built = m.cell_series(1, panel, slots, funding, HOUR)
    cell = m.run_cell("dr1-b1-1h", 1, panel, slots, funding, HOUR, resamples=200)
    np.testing.assert_array_equal(built.daily.net, cell.series.daily.net)
    np.testing.assert_array_equal(built.daily.net_free, cell.series.daily.net_free)
    np.testing.assert_array_equal(built.readings, cell.series.readings)
    assert built.readings.shape == panel.opens.shape
    assert built.book.weights.shape == panel.opens.shape
    with pytest.raises(ValueError):
        m.cell_series(1, panel, slots, funding, 4 * HOUR)


def test_run_cell_on_a_synthetic_market() -> None:
    panel, slots, funding = make_synthetic()
    cell = m.run_cell("dr1-b1-1h", 1, panel, slots, funding, HOUR, resamples=200)
    daily = cell.series.daily
    assert cell.outcome == "NOT READABLE"  # 40 days are fewer than 600
    assert int(daily.days.size) in (39, 40)
    assert cell.figures["days"] == float(daily.days.size)
    assert cell.uncovered_share == 0.0
    assert cell.held_share == 0.0
    assert cell.figures["heldBars"] == 0.0
    assert cell.figures["noReading"] == 0.0
    for name in m.FIGURE_NAMES:
        value = cell.figures[name]
        assert value is None or math.isfinite(value)
    long_daily = m.daily_fold(panel.open_ms, daily, cell.series.book.long)
    short_daily = m.daily_fold(panel.open_ms, daily, cell.series.book.short)
    np.testing.assert_allclose(long_daily + short_daily, daily.gross, rtol=0.0, atol=1e-12)
    np.testing.assert_allclose(daily.net, daily.gross - daily.cost - daily.funding, rtol=0.0, atol=1e-15)
    assert cell.net.draws.shape == (200,)
    assert cell.coverage.held_count > 0
    assert cell.coverage.uncovered_count == 0


def test_side_figures_follow_their_definitions() -> None:
    panel, slots, funding = make_synthetic()
    cell = m.run_cell("dr1-b5-1h", 5, panel, slots, funding, HOUR, resamples=200)
    daily, book = cell.series.daily, cell.series.book
    figures = cell.figures
    n_days = int(daily.days.size)
    assert figures["grossMean"] == float(np.mean(daily.gross))
    assert figures["costMean"] == float(np.mean(daily.cost))
    assert figures["fundingMean"] == float(np.mean(daily.funding))
    assert figures["netMean"] == float(np.mean(daily.net))
    assert figures["netFreeMean"] == float(np.mean(daily.net_free))
    assert figures["tradedPerDay"] == pytest.approx(float(np.sum(book.traded)) / n_days, rel=1e-12)
    assert figures["barsBetweenTrades"] == pytest.approx(float(np.mean(np.diff(np.flatnonzero(book.rebalanced)))))
    assert figures["sharpe"] == pytest.approx(
        float(np.mean(daily.net)) / float(np.std(daily.net, ddof=1)) * math.sqrt(365.0), rel=1e-12
    )
    # The 40 days start on 2023-01-01, so every day is in 2023.
    assert figures["net2023"] == float(np.mean(daily.net))
    assert figures["net2024"] is None
    first_held = int(np.argmax(np.any(book.weights != 0.0, axis=1)))
    assert figures["absNetWeight"] == pytest.approx(float(np.mean(np.abs(book.weights[first_held:].sum(axis=1)))))
    assert figures["longMean"] is not None and figures["shortMean"] is not None
    assert figures["longMean"] + figures["shortMean"] == pytest.approx(figures["grossMean"], abs=1e-12)


def test_run_cell_with_funding_cut_for_five_days_leaves_held_days_uncovered() -> None:
    panel, slots, funding = make_synthetic(cut_symbol="BTCUSDT")
    cell = m.run_cell("dr1-b1-1h", 1, panel, slots, funding, HOUR, resamples=200)
    assert cell.uncovered_share > 0.0
    assert cell.coverage.uncovered["BTCUSDT"].size >= 4
    assert all(cell.coverage.uncovered[symbol].size == 0 for symbol in m.COINS if symbol != "BTCUSDT")
    assert cell.outcome == "NOT READABLE"


# 8. The run-log result of a cell

EXTRA_NAMES = [
    "grossMean",
    "costMean",
    "fundingMean",
    "netMean",
    "netFreeMean",
    "tradedPerDay",
    "barsBetweenTrades",
    "longMean",
    "shortMean",
    "absNetWeight",
    "net2023",
    "net2024",
    "sharpe",
    "days",
    "heldBars",
    "noReading",
    "netLow",
    "netHigh",
    "netFreeLow",
    "netFreeHigh",
    "uncoveredShare",
    "heldShare",
    "outcome",
]
P_SENTENCE = (
    "The p of this record is the one-sided bootstrap p of a zero mean daily net, from the same resamples as the "
    "interval, recentred at zero. It restates the interval, is not a timing null, is not in DR1's outcome table and "
    "decides nothing."
)
COST_SENTENCE = (
    "taker fee 5 bps a side plus the coin's r4 slippage on the weight traded, funding from every settlement of the "
    "pull on the weight held before any fill"
)


def test_to_result_of_a_scored_cell(tmp_path: Path) -> None:
    panel, slots, funding = make_synthetic()
    cell = m.run_cell("dr1-b1-1h", 1, panel, slots, funding, HOUR, resamples=200)
    result = m.to_result(cell)
    planned = m.plan(context_of(good_config(), tmp_path))[:1]
    runner.validate_results(planned, [result])
    assert result.record_id == "dr1-b1-1h"
    assert result.cost == COST_SENTENCE
    assert result.notes.startswith(cell.outcome)
    assert P_SENTENCE in result.notes
    (segment,) = result.segments
    daily = cell.series.daily
    assert segment.label == "book"
    assert segment.observed == float(np.mean(daily.net))
    assert segment.net == pytest.approx(float(np.sum(daily.net)), abs=1e-15)
    assert segment.gross == pytest.approx(float(np.sum(daily.gross)), abs=1e-15)
    assert segment.null_name == "stationary-bootstrap-recentred"
    draws = np.asarray(segment.null_draws)
    assert draws.shape == (200,)
    assert float(np.mean(draws)) + segment.observed == pytest.approx(float(np.mean(cell.net.draws)), abs=1e-15)
    assert sum(year.n for year in segment.years) == int(daily.days.size)
    assert [year.year for year in segment.years] == [2023]
    assert segment.years[0].net == pytest.approx(float(np.sum(daily.net)), abs=1e-15)
    assert set(EXTRA_NAMES) <= set(segment.extra)
    assert segment.extra["outcome"] == 0.0
    assert all(value is None or math.isfinite(value) for value in segment.extra.values())
    # The values of the figures that the cell carries, copied exactly, and the side figures against `side_figures`.
    assert segment.extra["netLow"] == cell.net.low
    assert segment.extra["netHigh"] == cell.net.high
    assert segment.extra["netFreeLow"] == cell.net_free.low
    assert segment.extra["netFreeHigh"] == cell.net_free.high
    assert segment.extra["uncoveredShare"] == cell.uncovered_share
    assert segment.extra["heldShare"] == cell.held_share
    held_bars = int(np.count_nonzero(cell.series.book.ranked[1:] < dr1_book.MIN_RANKED))
    assert float(held_bars) == cell.figures["heldBars"]
    side = m.side_figures(panel, cell.series, held_bars)
    assert set(side) == set(m.FIGURE_NAMES)
    for name in m.FIGURE_NAMES:
        want = side[name]
        if want is None:
            assert segment.extra[name] is None, name
        else:
            assert segment.extra[name] == pytest.approx(want, abs=1e-12), name


def test_to_result_years_split_at_the_new_year() -> None:
    days = np.arange(
        np.datetime64("2023-12-30", "D").astype(np.int64), np.datetime64("2024-01-03", "D").astype(np.int64)
    )
    rows = np.arange(days.size, dtype=np.float64)
    daily = dr1_book.DailySeries(
        days=days, gross=rows, free=rows, cost=rows * 0.0, funding=rows * 0.0, net=rows, net_free=rows
    )
    book = dr1_book.BookResult(
        gross=rows,
        free=rows,
        cost=rows * 0.0,
        traded=rows * 0.0,
        long=rows,
        short=rows * 0.0,
        rebalanced=np.zeros(days.size, dtype=bool),
        ranked=np.zeros(days.size, dtype=np.int64),
        weights=np.ones((days.size, 1)),
        funding=(),
        m=np.zeros(1),
    )
    series = m.CellSeries(readings=np.zeros((days.size, 1)), book=book, daily=daily)
    cell = m.CellResult(
        cell_id="dr1-b1-1h",
        series=series,
        net=m.Scored(point=1.5, low=1.0, high=2.0, draws=np.linspace(1.0, 2.0, 150)),
        net_free=m.Scored(point=1.5, low=1.0, high=2.0, draws=np.linspace(1.0, 2.0, 150)),
        coverage=m.Coverage(held={}, uncovered={}, gaps={}),
        uncovered_share=0.0,
        held_share=0.0,
        outcome="PASS",
        figures={name: None for name in m.FIGURE_NAMES},
    )
    (segment,) = m.to_result(cell).segments
    assert [(year.year, year.n, year.gross, year.net) for year in segment.years] == [
        (2023, 2, 0.0 + 1.0, 0.0 + 1.0),
        (2024, 2, 2.0 + 3.0, 2.0 + 3.0),
    ]
    assert segment.extra["outcome"] == 1.0


def test_to_result_of_an_empty_series_has_no_figure(tmp_path: Path) -> None:
    panel, slots, funding = make_synthetic(silent=True)
    cell = m.run_cell("dr1-b1-1h", 1, panel, slots, funding, HOUR, resamples=200)
    assert cell.series.daily.days.size == 0
    assert cell.outcome == "NOT READABLE"
    assert cell.held_share == 1.0
    assert cell.uncovered_share == 0.0
    assert math.isnan(cell.net.point) and cell.net.draws.size == 0
    result = m.to_result(cell)
    planned = m.plan(context_of(good_config(), tmp_path))[:1]
    runner.validate_results(planned, [result])
    (segment,) = result.segments
    assert result.notes == "NOT READABLE: the book never held a position"
    assert segment.years == ()
    assert segment.gross is None and segment.net is None and segment.observed is None
    assert segment.null_draws is None and segment.null_name is None
    assert segment.extra["days"] == 0.0
    assert segment.extra["grossMean"] is None
    assert segment.extra["outcome"] == 0.0


# 9. Statement

FORM_1 = (
    "On 2023 and 2024 a depth-ranked book earned above zero after taker costs in {x} of 4 versions. This re-reads data "
    "the relation was found on and proves no edge. These four cells cannot be nominated, now or after any change of "
    "the rule: two years of data stand against three required, and a rule change applies only to modules not yet run. "
    "Whether a new depth module should be proposed is a separate question for you, and it would need its own answer "
    "on clause C11."
)
FORM_2 = (
    "On 2023 and 2024 the depth-ranked book lost after taker costs in all four versions. The lead is recorded as "
    "tested and negative under taker execution."
)
FORM_3 = (
    "On 2023 and 2024 the depth-ranked book after taker costs was against in {y} of 4 versions and unresolved in {x} "
    "({z} not readable). The lead is recorded as tested once. Two years were too short to tell a modest edge from none."
)


def outcomes_of(*values: str) -> dict[str, str]:
    return dict(zip(CELL_IDS, values, strict=True))


def test_statement_form_1_when_a_cell_passes() -> None:
    got = m.statement(outcomes_of("PASS", "UNRESOLVED", "UNRESOLVED", "UNRESOLVED"))
    assert got == FORM_1.format(x=1)
    assert "in 1 of 4 versions" in got
    assert m.statement(outcomes_of("PASS", "PASS", "AGAINST", "NOT READABLE")) == FORM_1.format(x=2)
    assert m.statement(outcomes_of("PASS", "PASS", "PASS", "PASS")) == FORM_1.format(x=4)


def test_statement_form_2_when_all_four_are_against() -> None:
    assert m.statement(outcomes_of("AGAINST", "AGAINST", "AGAINST", "AGAINST")) == FORM_2


def test_statement_form_3_otherwise() -> None:
    got = m.statement(outcomes_of("AGAINST", "AGAINST", "UNRESOLVED", "NOT READABLE"))
    assert got == FORM_3.format(y=2, x=1, z=1)
    assert m.statement(outcomes_of("NOT READABLE", "NOT READABLE", "NOT READABLE", "NOT READABLE")) == FORM_3.format(
        y=0, x=0, z=4
    )
    assert m.statement(outcomes_of("AGAINST", "AGAINST", "AGAINST", "UNRESOLVED")) == FORM_3.format(y=3, x=1, z=0)


def test_statement_refuses_a_wrong_set_of_outcomes() -> None:
    with pytest.raises(ValueError):
        m.statement({"dr1-b1-1h": "PASS"})
    with pytest.raises(ValueError):
        m.statement(outcomes_of("PASS", "PASS", "PASS", "MAYBE"))


# 10. Look-ahead cases


def test_the_look_ahead_cases_pass() -> None:
    cases = m.causal_cases(context_of(good_config(), Path("/nowhere")))
    assert [case.name for case in cases] == ["dr1-reading", "dr1-book"]
    assert [len(case.frame) for case in cases] == [864, 400]
    assert causality.check_all(cases, seed=41209) == 2


def test_the_reading_builder_that_reads_the_slot_at_the_close_is_caught() -> None:
    case = m.causal_cases(context_of(good_config(), Path("/nowhere")))[0]
    leaking = CausalCase(name="dr1-reading-leak", build=lambda frame: m.build_readings(frame, SLOT), frame=case.frame)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(leaking, seed=41209)


def test_the_reading_builder_uses_the_latest_slot_up_to_the_row() -> None:
    frame = pd.DataFrame(
        {
            "time": m.FIRST_OPEN_MS + np.arange(24, dtype=np.int64) * SLOT,
            "value1": np.arange(24, dtype=np.float64),
            "value5": -np.arange(24, dtype=np.float64),
            "present": np.ones(24, dtype=bool),
        }
    )
    frame.loc[[5, 6], "present"] = False
    out = m.build_readings(frame)
    # The bar that closes at s + 5 minutes reads the latest present slot that starts at or before s.
    assert out.loc[4, "reading1"] == 4.0 and out.loc[4, "reading5"] == -4.0
    assert out.loc[5, "reading1"] == 4.0
    assert out.loc[6, "reading1"] == 4.0
    assert out.loc[7, "reading1"] == 7.0
    assert out.loc[23, "reading1"] == 23.0
    assert out.index.equals(frame.index)


def test_the_book_builder_that_reads_two_rows_ahead_is_caught() -> None:
    case = m.causal_cases(context_of(good_config(), Path("/nowhere")))[1]
    leaking = CausalCase(name="dr1-book-leak", build=lambda frame: m.build_book(frame, 2), frame=case.frame)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(leaking, seed=41209)


def test_a_bars_own_reading_does_not_decide_at_its_open() -> None:
    # The row check cannot see a decision that uses the reading of the bar's own row, so this compares two frames. The
    # weights up to and including row t0 must not change when every reading from row t0 on is replaced.
    frame = m.causal_cases(context_of(good_config(), Path("/nowhere")))[1].frame
    rng = np.random.default_rng(41214)
    t0 = 200
    base = m.build_book(frame)
    later = frame.copy()
    for i in range(m.BOOK_COINS):
        later.loc[t0:, f"reading_{i}"] = rng.uniform(-1.0, 1.0, len(frame) - t0)
    pd.testing.assert_frame_equal(base.iloc[: t0 + 1], m.build_book(later).iloc[: t0 + 1], check_exact=True)
    # The readings before row t0 do decide: flipping their sign changes the weights up to row t0.
    flipped = frame.copy()
    for i in range(m.BOOK_COINS):
        flipped.loc[: t0 - 1, f"reading_{i}"] = -frame[f"reading_{i}"].iloc[:t0]
    assert not base.iloc[: t0 + 1].equals(m.build_book(flipped).iloc[: t0 + 1])
    # The weights are not all zero, so the comparison above is not vacuous.
    assert (base.filter(like="weight_").to_numpy() != 0.0).any()


# 11. The stop


def _fake_pull(directory: Path) -> depth.DepthPull:
    files = {
        symbol: (
            depth.DepthFile(
                symbol=symbol, day="2023-01-01", key="key", path=directory / "none.zip", first_time=None, last_time=None
            ),
        )
        for symbol in m.COINS
    }
    return depth.DepthPull(directory=directory, files=files)


def test_a_depth_count_stops_the_study_before_any_bar_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pull = _fake_pull(tmp_path)

    def fake_load(_pull: depth.DepthPull, symbol: str) -> depth.CoinDepth:
        report = {"outOfDayRows": 1 if symbol == "BTCUSDT" else 0, "rows": 5}
        return depth.CoinDepth(symbol=symbol, slots=empty_slots(), report=report)

    def fail(*_args: object, **_kwargs: object) -> None:
        pytest.fail("a bar was read after a depth stop")

    monkeypatch.setattr(depth, "open_depth_pull", lambda _directory: pull)
    monkeypatch.setattr(depth, "load_coin", fake_load)
    monkeypatch.setattr(t1_bars, "load_coin_bars", fail)
    paths = {name: tmp_path for name in m.DATASET_IDS}
    with pytest.raises(m.DepthStop, match="BTCUSDT: outOfDayRows 1"):
        m.load_market(paths)
    assert issubclass(m.DepthStop, ValueError)


def test_a_coin_with_no_depth_file_stops_the_study(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    noon = dt.BASE + 12 * HOUR
    files = {(symbol, "2023-01-01"): dt._levels(noon, dt.FULL) for symbol in m.COINS[:-1]}
    root = dt._make_pull(tmp_path / "depth", files)

    def fail(*_args: object, **_kwargs: object) -> None:
        pytest.fail("a bar was read after a depth stop")

    monkeypatch.setattr(t1_bars, "load_coin_bars", fail)
    paths = {name: tmp_path / name for name in m.DATASET_IDS}
    paths["um-bookdepth"] = root
    with pytest.raises(m.DepthStop, match="XRPUSDT: no depth file"):
        m.load_market(paths)


# 12. One run through the runner


def _write_sums(root: Path) -> None:
    lines = []
    for path in sorted((root / "zips").rglob("*.zip")):
        lines.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(root).as_posix()}\n")
    (root / "SHA256SUMS").write_text("".join(lines), encoding="utf-8")


def test_run_study_end_to_end_on_small_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The registered count of resamples is covered by the tests of `score_series`. Here the run itself is the subject.
    monkeypatch.setattr(m, "RESAMPLES", 200)
    start = dt.BASE
    assert start == m.FIRST_OPEN_MS
    seeds = (41231, 41232, 41233, 41234, 41235, 41236, 41237, 41238, 41239, 41240)
    perp = {symbol: bt.hourly(seeds[i], 10.0 * (i + 1), 72, start) for i, symbol in enumerate(m.COINS)}
    paths = bt.make_world(tmp_path / "world", perp)

    rng = np.random.default_rng(41241)
    files: dict[tuple[str, str], list[dt.Triple]] = {}
    for symbol in m.COINS:
        for offset, day in enumerate(("2023-01-01", "2023-01-02", "2023-01-03")):
            rows: list[dt.Triple] = []
            for slot in range(288):
                level = rng.uniform(1.0, 100.0, 4)
                rows.extend(
                    dt._levels(
                        start + offset * DAY + slot * SLOT, {-5: level[0], -1: level[1], 1: level[2], 5: level[3]}
                    )
                )
            files[(symbol, day)] = rows
    depth_root = dt._make_pull(tmp_path / "depth", files)
    _write_sums(depth_root)

    config = {
        "include_holdout_a": False,
        "include_lockbox": False,
        "seed": m.BOOT_SEED,
        "datasets": [
            {"id": "um-1h", "path": str(paths["um-1h"]), "kind": "sums"},
            {"id": "um-funding", "path": str(paths["um-funding"]), "kind": "sums"},
            {"id": "research-p3c", "path": str(paths["research-p3c"]), "kind": "export"},
            {"id": "um-bookdepth", "path": str(depth_root), "kind": "sums"},
        ],
    }
    revision = tmp_path / "REVISION"
    revision.write_text(f"{COMMIT}\n", encoding="utf-8")
    record = runner.run_study(
        m, "sandbox.studies.dr1_depth_rank", config, tmp_path / "out", revision_file=revision, now=lambda: FIXED_NOW
    )

    assert [row["recordId"] for row in record.rows] == CELL_IDS
    assert all(row["kind"] == "trial" and row["status"] == "ok" for row in record.rows)
    logged = (tmp_path / "out" / runlog.RUNS_FILE).read_text(encoding="utf-8").splitlines()
    assert len(logged) == 4
    names = {path.name for path in record.run_dir.iterdir()}
    assert {f"dr1-daily-{cell_id}.csv" for cell_id in CELL_IDS} | {"dr1-result.json"} <= names
    assert {"report.md", "result.json"} <= names
    payload = json.loads((record.run_dir / "dr1-result.json").read_text(encoding="utf-8"))
    assert [payload["cells"][cell_id]["outcome"] for cell_id in CELL_IDS] == ["NOT READABLE"] * 4
    assert set(payload["listing"]) == set(m.COINS)
    assert set(payload["readerReports"]) == set(m.COINS)
    assert set(payload["gaps"]) == {"1h", "4h"}
    assert payload["panels"]["1h"]["bars"] == 730 * 24
    assert payload["panels"]["4h"]["bars"] == 730 * 6
    report = (record.run_dir / "report.md").read_text(encoding="utf-8")
    assert m.HEADER_LINE in report
    assert "(4 not readable)" in report
    assert P_SENTENCE in report
    for header in (m.FIGURE_HEADER, m.LISTING_HEADER, m.BARS_HEADER, m.POWER_HEADER):
        assert header in report, header
    assert m.POWER_TABLE in report
    assert report.index(m.LISTING_HEADER) < report.index(m.BARS_HEADER) < report.index(m.POWER_HEADER)
    assert m.BARS_NOTE in report
    # Every coin has 72 hourly bars from the first open, so 18 bars of 4 hours, and no flat or torn bar.
    grids = {"1h": 730 * 24, "4h": 730 * 6}
    held = {"1h": 72, "4h": 18}
    expected_bars = [
        {
            "timeframe": timeframe,
            "symbol": symbol,
            "grid": grids[timeframe],
            "bars": held[timeframe],
            "torn": 0,
            "without": grids[timeframe] - held[timeframe],
            "spanned": held[timeframe],
            "droppedFlatWholeFrame": 0,
        }
        for timeframe in ("1h", "4h")
        for symbol in m.COINS
    ]
    assert len(payload["bars"]) == 20
    assert payload["bars"] == expected_bars
    for timeframe in ("1h", "4h"):
        row = next(item for item in expected_bars if item["timeframe"] == timeframe)
        assert "| " + " | ".join(str(row[name]) for name in m.BARS_COLUMNS) + " |" in report
    daily_lines = (record.run_dir / "dr1-daily-dr1-b1-1h.csv").read_text(encoding="utf-8").splitlines()
    assert daily_lines[0] == "day,gross,free,cost,funding,net,netFree"
    assert daily_lines[1].startswith("2023-01-0")
    assert len(daily_lines) > 1


# 13. The source


def test_the_module_holds_the_three_seed_literals_and_reads_no_environment() -> None:
    source = Path(m.__file__).read_text(encoding="utf-8")
    assert "environ" not in source
    assert "getenv" not in source
    eight = set(re.findall(r"(?<![\w.])\d{8}(?![\w.])", source))
    five = set(re.findall(r"(?<![\w.])\d{5}(?![\w.])", source))
    assert eight == {"20270231"}
    assert five == {"41900", "41901"}
