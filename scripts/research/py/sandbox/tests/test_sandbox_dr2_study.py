"""Tests for sandbox.studies.dr2_depth_fade_banded: the study of DR2. SANDBOX, exploration, no claim.

Synthetic data only: bar frames, depth slots and funding rows drawn in memory, hand-built small cases, and one run
through the runner on small folders built in `tmp_path`. Every seed in this file is a literal from 44100 to 44199. The
registered bootstrap seed of the module is read in one test and never drawn on: every test that reaches `score_series`,
`run_cell` or `run` uses the fixture `test_seed`, which sets the module's `BOOT_SEED` to 44100, and an automatic
fixture fails any draw made while the registered value is set.
"""

from __future__ import annotations

import ast
import gzip
import hashlib
import inspect
import json
import math
import re
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from r4 import costs as r4_costs
from r4 import data as r4_data
from r4 import stats as r4_stats
from sandbox import HISTORY_END, causality, depth, dr1_book, dr2_book, runlog, runner, t1_bars
from sandbox.bars import resample
from sandbox.causality import CausalCase
from sandbox.pulls import _zip_path
from sandbox.studies import dr1_depth_rank as dr1
from sandbox.studies import dr2_depth_fade_banded as m

COMMIT = "c" * 40
FIXED_NOW = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)
HOUR = 3_600_000
H4 = 4 * HOUR
DAY = 86_400_000
SLOT = 300_000
FIRST = dr1.FIRST_OPEN_MS
CELL_IDS = ["dr2-l1-b25", "dr2-l1-b50", "dr2-l5-b25", "dr2-l5-b50"]
REGISTERED_SEED = 20270251
NAN = float("nan")


# 1. Fixtures


@pytest.fixture
def test_seed(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """The module's bootstrap seed set to a test seed, and its cache of index sequences emptied before and after."""
    monkeypatch.setattr(m, "BOOT_SEED", 44100)
    m._INDEX_CACHE.clear()
    yield 44100
    m._INDEX_CACHE.clear()


@pytest.fixture(autouse=True)
def never_draw_on_the_registered_seed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any draw of index sequences while the module's seed is still the registered one."""
    real = m._indices

    def guarded(n: int, resamples: int) -> np.ndarray:
        assert m.BOOT_SEED != REGISTERED_SEED, "a test drew on the registered seed"
        return real(n, resamples)

    monkeypatch.setattr(m, "_indices", guarded)


# 2. Helpers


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
        study="sandbox.studies.dr2_depth_fade_banded",
        commit=COMMIT,
        config_hash="0" * 64,
        datasets=(),
        paths={entry["id"]: Path(entry["path"]) for entry in config["datasets"]},
        include_holdout_a=False,
        include_lockbox=False,
        seed=m.BOOT_SEED,
        run_dir=run_dir,
    )


def bar_frame(rng: np.random.Generator, count: int, price: float | None = None) -> pd.DataFrame:
    """4h bars from the first open of the span. A random walk, or a flat price when `price` is given."""
    if price is None:
        close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, count)))
        opens = np.concatenate(([100.0], close[:-1]))
    else:
        close = np.full(count, price)
        opens = np.full(count, price)
    return pd.DataFrame(
        {
            "openTime": FIRST + np.arange(count, dtype=np.int64) * H4,
            "open": opens,
            "high": np.maximum(opens, close) * 1.001,
            "low": np.minimum(opens, close) * 0.999,
            "close": close,
        }
    )


def funding_frame(settle_ms: Sequence[int], interval_hours: float = 8.0, rate: float = 0.0001) -> pd.DataFrame:
    """Funding rows as `t1_bars.load_funding_rows` gives them, each one millisecond past its hour."""
    stamps = np.array(settle_ms, dtype=np.int64) + 1
    return pd.DataFrame(
        {"time": stamps, "rate": np.full(stamps.size, rate), "intervalHours": np.full(stamps.size, interval_hours)}
    )


def funding_rows(rng: np.random.Generator, n_bars: int) -> pd.DataFrame:
    """Settlements every 8 hours from 8 hours before the span to past its end, with varying rates."""
    settle = FIRST - 8 * HOUR + np.arange(n_bars // 2 + 4, dtype=np.int64) * 8 * HOUR
    rows = funding_frame(settle.tolist())
    rows["rate"] = rng.normal(0.0, 0.0001, len(rows))
    return rows


def make_panel(
    rng: np.random.Generator, symbols: Sequence[str], n_bars: int, drops: dict[str, list[int]] | None = None
) -> dr1.Panel:
    frames: dict[str, pd.DataFrame] = {}
    for symbol in symbols:
        frame = bar_frame(rng, n_bars)
        rows = (drops or {}).get(symbol, [])
        frames[symbol] = frame.drop(index=rows).reset_index(drop=True) if rows else frame
    return dr1.build_panel(frames, H4, FIRST, FIRST + n_bars * H4)


def random_slots(rng: np.random.Generator, n_bars: int) -> depth.CoinSlots:
    """One slot per 5 minutes over the span, random values at both levels."""
    n_slots = n_bars * (H4 // SLOT)
    ones = np.ones(n_slots, dtype=np.int64)
    values = {1: rng.uniform(-1.0, 1.0, n_slots), 5: rng.uniform(-1.0, 1.0, n_slots)}
    start = FIRST + np.arange(n_slots, dtype=np.int64) * SLOT
    return depth.CoinSlots(start=start, snapshots=ones, value=values, kept={1: ones, 5: ones})


def scored(low: float, high: float) -> dr1.Scored:
    return dr1.Scored(point=0.0, low=low, high=high, draws=np.empty(0))


def funding_arrays(panel: dr1.Panel, funding_by_coin: dict[str, pd.DataFrame]) -> dict[str, tuple[Any, Any]]:
    """The settlements of each coin inside the span, written again for the direct calls of the book."""
    out: dict[str, tuple[Any, Any]] = {}
    for symbol in panel.symbols:
        rows = t1_bars.settlements(funding_by_coin[symbol])
        instants = rows["settleTime"].to_numpy(dtype=np.int64)
        keep = (instants >= panel.first_open_ms) & (instants <= panel.end_ms)
        out[symbol] = (instants[keep], rows["rate"].to_numpy(dtype=np.float64)[keep])
    return out


def loop_counts(panel: dr1.Panel, z: np.ndarray, first_day: int) -> tuple[int, int]:
    """The coin-bars of the series and the ones without a z, by a plain loop over the grid."""
    coin_bars = 0
    no_z = 0
    for t in range(int(panel.open_ms.size)):
        if int(panel.open_ms[t]) // DAY < first_day:
            continue
        for i in range(len(panel.symbols)):
            if not math.isfinite(panel.opens[t, i]):
                continue
            coin_bars += 1
            if not (t >= 1 and math.isfinite(panel.opens[t - 1, i]) and math.isfinite(z[t - 1, i])):
                no_z += 1
    return coin_bars, no_z


def expected_target(z: np.ndarray, has: np.ndarray, t: int, i: int) -> float:
    """The target of row t for coin i by the rule: minus tanh of the z of bar t - 2 over 3, NaN where none exists."""
    if t >= 2 and has[t - 1, i] and has[t - 2, i] and math.isfinite(z[t - 2, i]):
        return -math.tanh(float(z[t - 2, i]) / 3.0)
    return NAN


# 3. A small hand-built case: 18 bars of 4h, two coins, a series that starts on its second day


def hand_case(day0: int = 19358) -> tuple[dr1.Panel, m.CellSeries]:
    """Bars 0 to 5 are day0, 6 to 11 the next day, 12 to 17 the one after. The series holds the last two days.

    The numbers are binary fractions so that the means and sums are exact. Bar 2 holds values that lie before the
    series and must stay out of every figure that counts the bars of the series.
    """
    n_bars = 18
    open_ms = day0 * DAY + np.arange(n_bars, dtype=np.int64) * H4
    opens = np.full((n_bars, 2), 100.0)
    opens[7, 1] = NAN
    opens[17, 0] = NAN
    panel = dr1.Panel(
        symbols=("A", "B"),
        length_ms=H4,
        first_open_ms=int(open_ms[0]),
        end_ms=int(open_ms[-1]) + H4,
        open_ms=open_ms,
        opens=opens,
        closes=opens.copy(),
        bad_bars={"A": 0, "B": 0},
        missing={"A": 1, "B": 1},
    )
    traded = np.zeros(n_bars)
    traded[2] = 4.0
    traded[6], traded[7], traded[8], traded[9] = 0.25, 0.5, 0.125, 0.125
    fills = np.zeros((n_bars, 2), dtype=bool)
    fills[[7, 9, 14], 0] = True
    fills[[6, 8], 1] = True
    long = np.zeros(n_bars)
    long[2] = 9.0
    long[6:12] = 0.125
    long[12:] = 0.25
    short = np.zeros(n_bars)
    short[6:9] = -0.5
    rows = [
        (0.0, -0.25),
        (0.25, -0.25),
        (0.25, 0.0),
        (-0.25, 0.0),
        (-0.25, 0.0),
        (-0.25, 0.0),
        (-0.25, 0.25),
        (-0.25, 0.25),
        (0.25, 0.25),
        (0.25, 0.25),
        (0.25, 0.0),
        (0.25, 0.0),
    ]
    weights = np.zeros((n_bars, 2))
    weights[6:] = np.array(rows)
    no_z = np.zeros((n_bars, 2), dtype=bool)
    for t, i in ((2, 0), (6, 0), (8, 1), (17, 1)):
        no_z[t, i] = True
    book = dr2_book.BookResult(
        gross=long + short,
        free=long + short,
        cost=np.zeros(n_bars),
        traded=traded,
        long=long,
        short=short,
        weights=weights,
        fills=fills,
        targets=np.full((n_bars, 2), NAN),
        no_z=no_z,
        funding=(),
        m=np.zeros(2),
    )
    daily = dr1_book.DailySeries(
        days=np.array([day0 + 1, day0 + 2], dtype=np.int64),
        gross=np.array([-0.75, 1.5]),
        free=np.array([-0.5, 1.0]),
        cost=np.array([0.125, 0.25]),
        funding=np.array([0.0625, -0.0625]),
        net=np.array([-0.9375, 1.3125]),
        net_free=np.array([-0.6875, 0.8125]),
    )
    return panel, m.CellSeries(z=np.zeros((n_bars, 2)), book=book, daily=daily)


def empty_daily() -> dr1_book.DailySeries:
    nothing = np.empty(0)
    return dr1_book.DailySeries(
        days=np.empty(0, dtype=np.int64),
        gross=nothing,
        free=nothing,
        cost=nothing,
        funding=nothing,
        net=nothing,
        net_free=nothing,
    )


# 4. Constants, config and plan


def test_constants() -> None:
    assert m.BOOT_SEED == REGISTERED_SEED  # read here, never drawn on
    assert m.STUDY_ID == "dr2-depth-fade-banded"
    assert m.CELLS == (
        ("dr2-l1-b25", 1, 0.25),
        ("dr2-l1-b50", 1, 0.5),
        ("dr2-l5-b25", 5, 0.25),
        ("dr2-l5-b50", 5, 0.5),
    )
    assert [cell[0] for cell in m.CELLS] == CELL_IDS
    assert m.TIMEFRAME == "4h"
    assert m.LENGTH_MS == H4
    assert m.DATASET_IDS == ("um-1h", "um-funding", "research-p3c", "um-bookdepth")
    assert m.CONFIG_KEYS == ("include_holdout_a", "include_lockbox", "seed", "datasets")
    assert (m.RESAMPLES, m.MEAN_BLOCK, m.ALPHA) == (10_000, 20.0, 0.0125)
    assert inspect.signature(m.score_series).parameters["resamples"].default == 10_000
    assert m.NULL_NAME == "stationary-bootstrap-recentred"
    assert m.SEGMENT_LABEL == "book"
    assert m.HEADER_LINE == (
        "SANDBOX, exploration, no claim. DR2: four charged cells, read first and alone by the research lead."
    )
    assert m.NO_POSITION_NOTE == "NOT READABLE: the book never held a position"
    assert m.FIGURE_NAMES == (
        "grossMean",
        "costMean",
        "fundingMean",
        "netMean",
        "netFreeMean",
        "tradedPerDay",
        "tradesPerDay",
        "barsBetweenTrades",
        "longMean",
        "shortMean",
        "netWeight",
        "absNetWeight",
        "net2023",
        "net2024",
        "sharpe",
        "days",
        "coinBars",
        "noZ",
    )
    assert m.DepthStop is dr1.DepthStop
    assert issubclass(m.DepthStop, ValueError)


def test_the_power_table_prints_the_zero_row_as_dr2_states_it() -> None:
    lines = m.POWER_TABLE.splitlines()
    assert (
        lines[0]
        == "| True annual Sharpe of the book after costs | Chance of PASS | At a long-run variance factor of 1.3 |"
    )
    assert lines[1] == "| ---: | ---: | ---: |"
    assert lines[2:] == [
        "| 0.0 | 0.6% | 0.6% |",
        "| 0.5 | 4% | 3% |",
        "| 1.0 | 14% | 10% |",
        "| 1.5 | 35% | 26% |",
        "| 2.0 | 63% | 49% |",
        "| 3.0 | 96% | 89% |",
    ]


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
    too_few = good_config()
    too_few["datasets"] = too_few["datasets"][:3]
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
        changed(seed=44110),
        changed(seed=True),
        changed(seed=float(m.BOOT_SEED)),
        changed(datasets="um-1h"),
        too_few,
        two_of_one,
        extra_dataset,
        wrong_id,
    ]
    for config in bad:
        with pytest.raises(ValueError):
            m.parse_config(config)


def test_parse_config_follows_the_module_seed(test_seed: int) -> None:
    config = good_config()
    assert config["seed"] == test_seed
    assert m.parse_config(config) is None
    config["seed"] = REGISTERED_SEED
    with pytest.raises(ValueError):
        m.parse_config(config)


def test_plan_gives_four_trial_records_and_reads_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        pytest.fail("the plan read a file")

    monkeypatch.setattr(dr1, "load_market", fail)
    monkeypatch.setattr(depth, "open_depth_pull", fail)
    monkeypatch.setattr(t1_bars, "load_coin_bars", fail)
    planned = m.plan(context_of(good_config(), tmp_path / "does-not-exist"))
    runner.validate_plan(planned)
    assert [item.record_id for item in planned] == CELL_IDS
    for item in planned:
        assert item.kind == "trial"
        assert item.universe == "signal-10"
        assert item.span == (dr1.FIRST_OPEN_MS, dr1.END_MS)
        assert item.input == "order-book-quotes"
        assert item.horizon == "4h-8h"
        assert item.target == "direction"
        assert item.configurations == 1


# 5. The z of one depth level


def test_level_z_equals_trailing_z_of_the_stacked_readings() -> None:
    rng = np.random.default_rng(44111)
    symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    n_bars = 200
    panel = make_panel(rng, symbols, n_bars, drops={"ETHUSDT": [50, 51, 52, 120, 121, 199]})
    slots = {symbol: random_slots(rng, n_bars) for symbol in symbols}
    has = np.isfinite(panel.opens)
    assert not has.all()
    results = {}
    for level in (1, 5):
        readings, z = m.level_z(level, panel, slots)
        stacked = np.column_stack(
            [depth.readings(slots[symbol], level, panel.open_ms, panel.length_ms) for symbol in symbols]
        )
        np.testing.assert_array_equal(readings, stacked)
        np.testing.assert_array_equal(z, dr2_book.trailing_z(stacked, has))
        assert readings.shape == z.shape == panel.opens.shape
        assert np.isfinite(z).any()
        assert np.isnan(z[~has]).all()
        results[level] = z
    assert not np.array_equal(results[1], results[5], equal_nan=True)
    with pytest.raises(ValueError):
        m.level_z(2, panel, slots)


# 6. One cell


def test_cell_series_and_run_cell_on_a_synthetic_market(test_seed: int) -> None:
    rng = np.random.default_rng(44121)
    n_bars = 720  # 120 days
    symbols = dr1.COINS
    drops = {
        "ADAUSDT": [150, 151, 400],
        "BNBUSDT": list(range(10, 24)),
        "ETHUSDT": [n_bars - 1],
        "SOLUSDT": [300],
    }
    panel = make_panel(rng, symbols, n_bars, drops=drops)
    funding_by_coin = {symbol: funding_rows(rng, n_bars) for symbol in symbols}
    has = np.isfinite(panel.opens)
    readings = rng.normal(0.0, 1.0, panel.opens.shape)
    z = dr2_book.trailing_z(readings, has)
    z[rng.random(z.shape) < 0.05] = np.nan
    assert not has.all()

    built = m.cell_series(z, 0.25, panel, funding_by_coin)
    direct = dr2_book.run_book(
        panel.open_ms,
        panel.opens,
        panel.closes,
        z,
        panel.symbols,
        [r4_costs.coin_slippage_bps(symbol) for symbol in symbols],
        funding_arrays(panel, funding_by_coin),
        panel.length_ms,
        0.25,
    )
    for name in ("gross", "free", "cost", "traded", "long", "short", "weights", "fills", "targets", "no_z", "m"):
        np.testing.assert_array_equal(getattr(built.book, name), getattr(direct, name), err_msg=name)
    assert built.book.funding == direct.funding
    assert built.z is z
    expected_daily = dr2_book.daily_series(panel.open_ms, direct)
    for name in ("days", "gross", "free", "cost", "funding", "net", "net_free"):
        np.testing.assert_array_equal(getattr(built.daily, name), getattr(expected_daily, name), err_msg=name)
    # The costs are charged: fees and slippage on what was traded, and funding on what was held.
    assert float(np.sum(built.book.cost)) > 0.0
    assert len(built.book.funding) > 0
    assert float(np.sum(built.daily.funding)) != 0.0
    assert built.daily.days.size > 100

    cell = m.run_cell("dr2-l1-b25", z, 0.25, panel, funding_by_coin, resamples=200)
    np.testing.assert_array_equal(cell.series.daily.net, built.daily.net)
    covered = dr1.coverage(panel, direct.weights, funding_by_coin)
    assert cell.uncovered_share == covered.share
    assert cell.coverage.held_count == covered.held_count > 0
    assert cell.coverage.uncovered_count == covered.uncovered_count
    for symbol in symbols:
        np.testing.assert_array_equal(cell.coverage.held[symbol], covered.held[symbol])
        np.testing.assert_array_equal(cell.coverage.uncovered[symbol], covered.uncovered[symbol])
        assert cell.coverage.gaps[symbol] == covered.gaps[symbol]

    first_day = int(built.daily.days[0])
    coin_bars, no_z = loop_counts(panel, z, first_day)
    assert (cell.coin_bars, cell.no_z) == (coin_bars, no_z)
    assert cell.no_z_share == no_z / coin_bars
    assert 0 < no_z < coin_bars
    # The last bar is counted: nine coins have a bar there, and the count with the last row left out is smaller.
    assert int(np.isfinite(panel.opens[-1]).sum()) == 9
    shorter = dr1.Panel(
        symbols=panel.symbols,
        length_ms=panel.length_ms,
        first_open_ms=panel.first_open_ms,
        end_ms=panel.end_ms,
        open_ms=panel.open_ms[:-1],
        opens=panel.opens[:-1],
        closes=panel.closes[:-1],
        bad_bars=panel.bad_bars,
        missing=panel.missing,
    )
    assert loop_counts(shorter, z[:-1], first_day)[0] == coin_bars - 9
    assert m.coin_bar_counts(panel, built.book, built.daily) == (coin_bars, no_z, no_z / coin_bars)

    again = m.score_series(built.daily.net, resamples=200, verify_r4=False)
    assert (cell.net.point, cell.net.low, cell.net.high) == (again.point, again.low, again.high)
    assert cell.outcome == dr1.cell_outcome(
        cell.uncovered_share, int(cell.series.daily.days.size), cell.no_z_share, cell.net, cell.net_free
    )
    assert cell.outcome == "NOT READABLE"  # 120 days are fewer than 600
    assert cell.figures["days"] == float(built.daily.days.size)
    assert cell.figures["coinBars"] == float(coin_bars)
    assert cell.figures["noZ"] == float(no_z)
    assert set(cell.figures) == set(m.FIGURE_NAMES)


def test_a_band_of_one_half_trades_less_than_a_band_of_one_quarter() -> None:
    rng = np.random.default_rng(44122)
    symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    panel = make_panel(rng, symbols, 400)
    funding_by_coin = {symbol: funding_rows(rng, 400) for symbol in symbols}
    z = dr2_book.trailing_z(rng.normal(0.0, 1.0, panel.opens.shape), np.isfinite(panel.opens))
    narrow = m.cell_series(z, 0.25, panel, funding_by_coin)
    wide = m.cell_series(z, 0.5, panel, funding_by_coin)
    assert int(narrow.book.fills.sum()) > int(wide.book.fills.sum()) > 0
    assert float(np.sum(narrow.book.traded)) > float(np.sum(wide.book.traded))


# 7. The lag, at the level of the study


def test_the_target_at_c_uses_the_z_of_the_bar_that_closed_at_c_minus_4h() -> None:
    rng = np.random.default_rng(44131)
    symbols = ("BTCUSDT", "ETHUSDT")
    n_bars = 100
    panel = make_panel(rng, symbols, n_bars)
    funding_by_coin = {symbol: funding_rows(rng, n_bars) for symbol in symbols}
    per_bar = H4 // SLOT
    bar_of_slot = np.arange(n_bars * per_bar) // per_bar
    # Coin 0 reads (-1) to the power of the bar number times a little above 1, so that its z flips sign every bar.
    wobble = 1.0 + 0.1 * rng.uniform(0.0, 1.0, n_bars)
    alternating = ((-1.0) ** np.arange(n_bars) * wobble)[bar_of_slot]
    ones = np.ones(n_bars * per_bar, dtype=np.int64)
    start = FIRST + np.arange(n_bars * per_bar, dtype=np.int64) * SLOT
    slots = {
        "BTCUSDT": depth.CoinSlots(
            start=start, snapshots=ones, value={1: alternating, 5: alternating}, kept={1: ones, 5: ones}
        ),
        "ETHUSDT": random_slots(rng, n_bars),
    }
    readings, z = m.level_z(1, panel, slots)
    # The reading of a bar is the value of the last slot inside it.
    np.testing.assert_array_equal(readings[:, 0], ((-1.0) ** np.arange(n_bars) * wobble))
    built = m.cell_series(z, 0.25, panel, funding_by_coin)
    has = np.isfinite(panel.opens)
    targets = built.book.targets
    for i in range(2):
        for t in range(n_bars):
            want = expected_target(z, has, t, i)
            if math.isnan(want):
                assert math.isnan(targets[t, i]), (t, i)
            else:
                assert targets[t, i] == want, (t, i)
    finite = np.isfinite(targets[:, 0])
    assert finite[31:].all() and not finite[:31].any()
    for t in range(32, n_bars):
        z_now, z_prev, z_old = z[t - 1, 0], z[t - 2, 0], z[t - 3, 0]
        # The z of the bar closing at c and the z of the bar that closed at c - 8h have the other sign.
        assert np.sign(z_now) == -np.sign(z_prev) != 0.0
        assert np.sign(z_old) == -np.sign(z_prev)
        assert targets[t, 0] == -math.tanh(z_prev / 3.0)
        # So a build with lag 0 or lag 2 would not give this value.
        assert targets[t, 0] != -math.tanh(z_now / 3.0)
        assert targets[t, 0] != -math.tanh(z_old / 3.0)


@pytest.mark.parametrize("band", [0.25, 0.5])
@pytest.mark.parametrize("sign", [1.0, -1.0])
def test_a_flat_coin_opens_just_above_the_threshold_of_the_band_and_stays_flat_just_below(
    band: float, sign: float
) -> None:
    rng = np.random.default_rng(44132)
    n_bars = 8
    panel = dr1.build_panel({"BTCUSDT": bar_frame(rng, n_bars, price=100.0)}, H4, FIRST, FIRST + n_bars * H4)
    funding_by_coin = {"BTCUSDT": funding_rows(rng, n_bars)}
    threshold = 3.0 * math.atanh(band)

    def z_with(first: float, second: float = NAN) -> np.ndarray:
        z = np.full((n_bars, 1), NAN)
        z[0, 0] = first
        z[1, 0] = second
        return z

    above = m.cell_series(z_with(sign * threshold * 1.01), band, panel, funding_by_coin).book
    assert above.fills[2, 0] and int(above.fills.sum()) == 1
    assert abs(above.targets[2, 0]) > band
    assert above.weights[2, 0] == pytest.approx(above.targets[2, 0] * dr2_book.SLEEVE, abs=1e-12)
    assert above.weights[2, 0] * sign < 0.0  # a positive z is a short, a negative z is a long
    below = m.cell_series(z_with(sign * threshold * 0.99), band, panel, funding_by_coin)
    assert abs(below.book.targets[2, 0]) < band
    assert not below.book.fills.any()
    assert not (below.book.weights != 0.0).any()
    assert below.daily.days.size == 0

    # A position that was opened at a target of 0.6 holds while the new target stays within the band of it, and is
    # traded as soon as the new target is further than the band from it.
    first_target = -sign * 0.6
    z_first = -3.0 * math.atanh(first_target)
    for distance, trades in ((band - 0.001, False), (band + 0.001, True)):
        second_target = first_target + sign * distance
        z_second = -3.0 * math.atanh(second_target)
        book = m.cell_series(z_with(z_first, z_second), band, panel, funding_by_coin).book
        assert book.fills[2, 0]
        assert book.targets[3, 0] == pytest.approx(second_target, abs=1e-12)
        assert bool(book.fills[3, 0]) is trades


# 8. The interval and its draws


def test_score_series_equals_bootstrap_ci_exactly(test_seed: int) -> None:
    series = (
        np.random.default_rng(44106).normal(0.001, 0.02, 3),
        np.random.default_rng(44107).normal(0.001, 0.02, 50),
        np.random.default_rng(44108).normal(0.001, 0.02, 730),
    )
    for arr in series:
        got = m.score_series(arr, resamples=200, verify_r4=True)
        ref = r4_stats.bootstrap_ci(arr, lambda a: float(np.mean(a)), 200, m.MEAN_BLOCK, 44100, alpha=m.ALPHA)
        assert (got.point, got.low, got.high) == ref
        assert got.draws.shape == (200,)
        ordered = np.sort(got.draws)
        assert got.low == r4_stats._percentile(ordered, m.ALPHA / 2.0)
        assert got.high == r4_stats._percentile(ordered, 1.0 - m.ALPHA / 2.0)
        assert got.point == float(np.mean(arr))
    # One entry per (length, resamples).
    assert sorted(m._INDEX_CACHE) == [(3, 200), (50, 200), (730, 200)]
    m.score_series(series[1], resamples=200)
    m.score_series(series[1], resamples=100)
    assert sorted(m._INDEX_CACHE) == [(3, 200), (50, 100), (50, 200), (730, 200)]


def test_the_two_series_of_one_cell_draw_the_same_index_sequences(test_seed: int) -> None:
    first = np.random.default_rng(44109).normal(0.0, 0.01, 50)
    second = np.random.default_rng(44112).normal(0.0, 0.01, 50)
    one = m.score_series(first, resamples=200)
    two = m.score_series(second, resamples=200)
    assert list(m._INDEX_CACHE) == [(50, 200)]
    indices = m._INDEX_CACHE[(50, 200)]
    np.testing.assert_array_equal(one.draws, np.array([float(np.mean(first[row])) for row in indices]))
    np.testing.assert_array_equal(two.draws, np.array([float(np.mean(second[row])) for row in indices]))
    # The cached sequences are the ones `bootstrap_ci` draws for this length and seed.
    rng = np.random.default_rng(44100)
    for row in indices[:5]:
        np.testing.assert_array_equal(row, r4_stats.stationary_bootstrap_indices(50, m.MEAN_BLOCK, rng))


def test_score_series_at_the_registered_resamples(test_seed: int) -> None:
    arr = np.random.default_rng(44113).normal(0.0, 0.01, 30)
    got = m.score_series(arr)
    ref = r4_stats.bootstrap_ci(arr, lambda a: float(np.mean(a)), 10_000, 20.0, 44100, alpha=0.0125)
    assert (got.point, got.low, got.high) == ref
    assert got.draws.shape == (10_000,)
    assert not np.array_equal(got.draws, np.sort(got.draws))
    assert got.low <= got.point <= got.high


def test_score_series_empty_and_bad_input(test_seed: int) -> None:
    empty = m.score_series(np.empty(0))
    assert math.isnan(empty.point) and math.isnan(empty.low) and math.isnan(empty.high)
    assert empty.draws.size == 0
    with pytest.raises(ValueError):
        m.score_series(np.zeros((2, 2)))
    with pytest.raises(ValueError):
        m.score_series([0.1, 0.2], resamples=0)
    with pytest.raises(ValueError):
        m.score_series([0.1, 0.2], resamples=True)


def test_score_series_raises_when_the_cache_and_r4_disagree(test_seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    arr = np.random.default_rng(44114).normal(0.0, 0.01, 20)
    monkeypatch.setattr(r4_stats, "bootstrap_ci", lambda *args, **kwargs: (0.0, 0.0, 0.0))
    with pytest.raises(RuntimeError):
        m.score_series(arr, resamples=200, verify_r4=True)
    assert m.score_series(arr, resamples=200, verify_r4=False).draws.size == 200


def test_the_module_seed_is_read_when_the_scorer_is_called(test_seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    # The fixture empties the cache before and after. The two seeds set below are test seeds of this file's range.
    arr = np.random.default_rng(44115).normal(0.0, 0.01, 40)
    monkeypatch.setattr(m, "BOOT_SEED", 44101)
    m._INDEX_CACHE.clear()
    first = m.score_series(arr, resamples=200)
    monkeypatch.setattr(m, "BOOT_SEED", 44102)
    m._INDEX_CACHE.clear()
    second = m.score_series(arr, resamples=200)
    m._INDEX_CACHE.clear()
    assert first.point == second.point
    assert not np.array_equal(first.draws, second.draws)


# 9. The outcome


def test_the_outcome_table_one_case_per_row() -> None:
    pos, neg, span = scored(0.1, 0.3), scored(-0.3, -0.1), scored(-0.1, 0.1)
    assert dr1.cell_outcome(0.0, 700, 0.0, pos, pos) == "PASS"
    assert dr1.cell_outcome(0.0, 700, 0.0, neg, pos) == "AGAINST"
    assert dr1.cell_outcome(0.0, 700, 0.0, neg, neg) == "AGAINST"
    assert dr1.cell_outcome(0.0, 700, 0.0, span, span) == "UNRESOLVED"
    assert dr1.cell_outcome(0.0, 700, 0.0, span, pos) == "UNRESOLVED"
    assert dr1.cell_outcome(0.0, 700, 0.0, pos, neg) == "UNRESOLVED"
    assert dr1.cell_outcome(0.0, 700, 0.0, pos, scored(-0.1, 0.3)) == "UNRESOLVED"
    # A bound of exactly 0.0 is neither above nor below zero.
    assert dr1.cell_outcome(0.0, 700, 0.0, scored(0.0, 0.3), pos) == "UNRESOLVED"
    assert dr1.cell_outcome(0.0, 700, 0.0, pos, scored(0.0, 0.3)) == "UNRESOLVED"
    assert dr1.cell_outcome(0.0, 700, 0.0, scored(-0.3, 0.0), neg) == "UNRESOLVED"


def test_the_three_not_readable_thresholds_just_under_and_just_over() -> None:
    pos, neg = scored(0.1, 0.3), scored(-0.3, -0.1)
    # Exactly 1 percent uncovered, exactly 600 days and exactly 5 percent without a z are readable.
    assert dr1.cell_outcome(0.01, 600, 0.05, pos, pos) == "PASS"
    assert dr1.cell_outcome(0.01, 600, 0.05, neg, neg) == "AGAINST"
    assert dr1.cell_outcome(0.0099, 700, 0.0, pos, pos) == "PASS"
    assert dr1.cell_outcome(0.0101, 700, 0.0, pos, pos) == "NOT READABLE"
    assert dr1.cell_outcome(0.0, 601, 0.0, pos, pos) == "PASS"
    assert dr1.cell_outcome(0.0, 599, 0.0, pos, pos) == "NOT READABLE"
    assert dr1.cell_outcome(0.0, 700, 0.0499, pos, pos) == "PASS"
    assert dr1.cell_outcome(0.0, 700, 0.0501, pos, pos) == "NOT READABLE"
    # Not readable is checked first, whatever the intervals say.
    assert dr1.cell_outcome(0.5, 10, 1.0, neg, neg) == "NOT READABLE"
    assert dr1.cell_outcome(0.0, 0, 0.0, scored(NAN, NAN), scored(NAN, NAN)) == "NOT READABLE"


def test_the_share_without_a_z_decides_the_outcome_of_a_cell(test_seed: int) -> None:
    rng = np.random.default_rng(44123)
    symbols = ("BTCUSDT", "ETHUSDT")
    n_bars = 4200  # 700 days
    panel = make_panel(rng, symbols, n_bars)
    funding_by_coin = {symbol: funding_rows(rng, n_bars) for symbol in symbols}
    z = dr2_book.trailing_z(rng.normal(0.0, 1.0, panel.opens.shape), np.isfinite(panel.opens))

    whole = m.run_cell("dr2-l1-b25", z, 0.25, panel, funding_by_coin, resamples=200)
    assert whole.series.daily.days.size >= 600
    assert whole.uncovered_share == 0.0
    assert whole.no_z_share == 0.0
    assert whole.outcome in ("PASS", "AGAINST", "UNRESOLVED")
    assert whole.outcome == dr1.cell_outcome(0.0, int(whole.series.daily.days.size), 0.0, whole.net, whole.net_free)

    holed = z.copy()
    holed[rng.random(holed.shape) < 0.10] = np.nan
    cell = m.run_cell("dr2-l1-b25", holed, 0.25, panel, funding_by_coin, resamples=200)
    assert cell.series.daily.days.size >= 600
    assert cell.uncovered_share == 0.0
    assert 0.05 < cell.no_z_share < 0.2
    assert cell.outcome == "NOT READABLE"
    assert cell.figures["noZ"] > 0.0
    assert cell.no_z / cell.coin_bars == cell.no_z_share

    # Between the two thresholds: 3 percent without a z is readable, where 3 percent uncovered would not be.
    # An exchange of the two shares in the call of the outcome would show here as NOT READABLE.
    light = z.copy()
    light[rng.random(light.shape) < 0.03] = np.nan
    thin = m.run_cell("dr2-l1-b25", light, 0.25, panel, funding_by_coin, resamples=200)
    thin_days = int(thin.series.daily.days.size)
    assert thin_days >= 600
    assert thin.uncovered_share == 0.0
    assert 0.01 < thin.no_z_share < 0.05
    assert thin.outcome in ("PASS", "AGAINST", "UNRESOLVED")
    assert thin.outcome == dr1.cell_outcome(0.0, thin_days, thin.no_z_share, thin.net, thin.net_free)


# 10. The side figures


def test_side_figures_by_hand() -> None:
    panel, series = hand_case()
    assert m.coin_bar_counts(panel, series.book, series.daily) == (22, 3, 3 / 22)
    figures = m.side_figures(panel, series, 22, 3)
    assert set(figures) == set(m.FIGURE_NAMES)
    want = {
        "grossMean": 0.375,
        "costMean": 0.1875,
        "fundingMean": 0.0,
        "netMean": 0.1875,
        "netFreeMean": 0.0625,
        "tradedPerDay": 0.5,
        "tradesPerDay": 2.5,
        "barsBetweenTrades": 3.0,
        "longMean": 1.125,
        "shortMean": -0.75,
        "netWeight": 0.75 / 12,
        "absNetWeight": 2.75 / 12,
        "net2023": 0.1875,
        "sharpe": 0.1875 / (2.25 / math.sqrt(2.0)) * math.sqrt(365.0),
        "days": 2.0,
        "coinBars": 22.0,
        "noZ": 3.0,
    }
    for name, value in want.items():
        assert figures[name] == pytest.approx(value, rel=1e-12, abs=1e-15), name
    assert figures["net2024"] is None
    assert figures["longMean"] + figures["shortMean"] == pytest.approx(figures["grossMean"], abs=1e-15)


def test_side_figures_split_the_net_by_year() -> None:
    # The two days of the series are 2023-12-31 and 2024-01-01.
    panel, series = hand_case(day0=19721)
    assert str(np.datetime_as_string(series.daily.days.astype("datetime64[D]")[0])) == "2023-12-31"
    figures = m.side_figures(panel, series, 22, 3)
    assert figures["net2023"] == -0.9375
    assert figures["net2024"] == 1.3125


def test_side_figures_none_cases() -> None:
    panel, series = hand_case()
    none_series = replace(series, daily=empty_daily())
    figures = m.side_figures(panel, none_series, 0, 0)
    assert {name for name, value in figures.items() if value is not None} == {"days", "coinBars", "noZ"}
    assert (figures["days"], figures["coinBars"], figures["noZ"]) == (0.0, 0.0, 0.0)

    one_day = dr1_book.DailySeries(
        days=series.daily.days[:1],
        gross=series.daily.gross[:1],
        free=series.daily.free[:1],
        cost=series.daily.cost[:1],
        funding=series.daily.funding[:1],
        net=series.daily.net[:1],
        net_free=series.daily.net_free[:1],
    )
    figures = m.side_figures(panel, replace(series, daily=one_day), 22, 3)
    assert figures["sharpe"] is None
    assert figures["netMean"] == -0.9375
    assert figures["days"] == 1.0

    flat_net = replace(series.daily, net=np.array([0.5, 0.5]))
    assert m.side_figures(panel, replace(series, daily=flat_net), 22, 3)["sharpe"] is None

    one_fill = np.zeros((18, 2), dtype=bool)
    one_fill[7, 0] = True
    lonely = replace(series, book=replace(series.book, fills=one_fill))
    figures = m.side_figures(panel, lonely, 22, 3)
    assert figures["barsBetweenTrades"] is None
    assert figures["tradesPerDay"] == 0.5
    no_fill = replace(series, book=replace(series.book, fills=np.zeros((18, 2), dtype=bool)))
    figures = m.side_figures(panel, no_fill, 22, 3)
    assert figures["barsBetweenTrades"] is None
    assert figures["tradesPerDay"] == 0.0


def test_coin_bar_counts_leave_out_the_bars_before_the_series_and_count_the_last_bar() -> None:
    panel, series = hand_case()
    # Bars 6 to 17 of two coins are 24 coin-bars, two of them have no bar. The flag at bar 2 lies before the series.
    assert m.coin_bar_counts(panel, series.book, series.daily) == (22, 3, 3 / 22)
    assert bool(series.book.no_z[17, 1]) and bool(series.book.no_z[2, 0])
    nothing = m.coin_bar_counts(panel, series.book, empty_daily())
    assert nothing == (0, 0, 0.0)


# 11. The run-log result of a cell

EXTRA_NAMES = [
    *m.FIGURE_NAMES,
    "netLow",
    "netHigh",
    "netFreeLow",
    "netFreeHigh",
    "uncoveredShare",
    "noZShare",
    "outcome",
]
P_SENTENCE = (
    "The p of this record is the one-sided bootstrap p of a zero mean daily net, from the same resamples as the "
    "interval, recentred at zero. It restates the interval, is not a timing null, is not in DR2's outcome table and "
    "decides nothing."
)
COST_SENTENCE = (
    "taker fee 5 bps a side plus the coin's r4 slippage on the weight traded, funding from every settlement of the "
    "pull on the weight held before any fill"
)


def hand_cell(series: m.CellSeries, panel: dr1.Panel, outcome: str, with_draws: bool = True) -> m.CellResult:
    draws = np.linspace(1.0, 2.0, 150) if with_draws else np.empty(0)
    point = 1.5 if with_draws else NAN
    low, high = (1.0, 2.0) if with_draws else (NAN, NAN)
    days = int(series.daily.days.size)
    coin_bars, no_z, share = (22, 3, 3 / 22) if days else (0, 0, 0.0)
    return m.CellResult(
        cell_id="dr2-l1-b25",
        series=series,
        net=dr1.Scored(point=point, low=low, high=high, draws=draws),
        net_free=dr1.Scored(point=point, low=low - 0.25, high=high + 0.25, draws=draws),
        coverage=dr1.Coverage(held={}, uncovered={}, gaps={}),
        uncovered_share=0.0,
        coin_bars=coin_bars,
        no_z=no_z,
        no_z_share=share,
        outcome=outcome,
        figures=m.side_figures(panel, series, coin_bars, no_z),
    )


def test_to_result_of_a_scored_cell(tmp_path: Path) -> None:
    panel, series = hand_case(day0=19721)
    cell = hand_cell(series, panel, "PASS")
    result = m.to_result(cell)
    planned = m.plan(context_of(good_config(), tmp_path))[:1]
    runner.validate_results(planned, [result])
    assert result.record_id == "dr2-l1-b25"
    assert result.cost == COST_SENTENCE
    assert result.notes == f"PASS. {P_SENTENCE}"
    (segment,) = result.segments
    daily = series.daily
    assert segment.label == "book"
    assert segment.observed == 1.5
    assert segment.net == pytest.approx(float(np.sum(daily.net)), abs=1e-15)
    assert segment.gross == pytest.approx(float(np.sum(daily.gross)), abs=1e-15)
    assert segment.null_name == "stationary-bootstrap-recentred"
    draws = np.asarray(segment.null_draws)
    np.testing.assert_array_equal(draws, np.linspace(1.0, 2.0, 150) - 1.5)
    assert float(np.mean(draws)) + segment.observed == pytest.approx(1.5, abs=1e-12)
    # The two days are 2023-12-31 and 2024-01-01, one day in each year.
    assert [(year.year, year.n) for year in segment.years] == [(2023, 1), (2024, 1)]
    assert [(year.gross, year.net) for year in segment.years] == [(-0.75, -0.9375), (1.5, 1.3125)]
    assert set(segment.extra) == set(EXTRA_NAMES)
    assert all(value is None or math.isfinite(value) for value in segment.extra.values())
    assert segment.extra["outcome"] == 1.0
    assert segment.extra["netLow"] == 1.0 and segment.extra["netHigh"] == 2.0
    assert segment.extra["netFreeLow"] == 0.75 and segment.extra["netFreeHigh"] == 2.25
    assert segment.extra["uncoveredShare"] == 0.0
    assert segment.extra["noZShare"] == 3 / 22
    for name in m.FIGURE_NAMES:
        assert segment.extra[name] == cell.figures[name], name


def test_to_result_of_an_empty_series_has_no_figure(tmp_path: Path) -> None:
    panel, series = hand_case()
    empty = replace(series, daily=empty_daily())
    cell = hand_cell(empty, panel, "NOT READABLE", with_draws=False)
    result = m.to_result(cell)
    planned = m.plan(context_of(good_config(), tmp_path))[:1]
    runner.validate_results(planned, [result])
    (segment,) = result.segments
    assert result.cost == COST_SENTENCE
    assert result.notes == "NOT READABLE: the book never held a position"
    assert segment.years == ()
    assert segment.gross is None and segment.net is None and segment.observed is None
    assert segment.null_draws is None and segment.null_name is None
    assert segment.extra["days"] == 0.0
    assert segment.extra["grossMean"] is None
    assert segment.extra["outcome"] == 0.0
    assert segment.extra["netLow"] is None


# 12. Statement

FORM_1 = (
    "On 2023 and 2024 the banded per-coin fade of 4h depth imbalance earned above zero after taker costs in {x} of 4 "
    "versions. This re-reads data the relation was found on and proves no edge. These cells cannot be nominated under "
    "the signed rule: two calendar years stand against the three of clause C1 item 4, the study writes no delay arm "
    "and no baseline (items 3 and 6), it is not a module and no scan reads it, and the C11 exception covers this "
    "diagnostic only. The lead proposes no change that would alter this. Whether a depth module should be proposed "
    "is a separate question for you, and it would need its own answer on clause C11."
)
FORM_2 = (
    "On 2023 and 2024 the banded per-coin fade of 4h depth imbalance lost after taker costs in all four versions. "
    "With DR1, both forms of the depth lead are recorded as tested and negative under taker execution in the versions "
    "run (this scale, z window, these two bands)."
)
FORM_3 = (
    "On 2023 and 2024 the banded per-coin fade of 4h depth imbalance could not be read in any of its four versions "
    "(the data checks of the outcome table failed). Nothing is recorded about the lead from this study."
)
FORM_4 = (
    "On 2023 and 2024 the banded per-coin fade of 4h depth imbalance after taker costs was against in {y} of 4 "
    "versions, unresolved in {x} and not readable in {w}. The lead is recorded as tested once in this form. Two years "
    "were too short to tell a modest edge from none."
)


def outcomes_of(*values: str) -> dict[str, str]:
    return dict(zip(CELL_IDS, values, strict=True))


def test_statement_form_1_when_a_cell_passes() -> None:
    assert m.statement(outcomes_of("PASS", "UNRESOLVED", "UNRESOLVED", "UNRESOLVED")) == FORM_1.format(x=1)
    assert m.statement(outcomes_of("AGAINST", "AGAINST", "NOT READABLE", "PASS")) == FORM_1.format(x=1)
    assert m.statement(outcomes_of("PASS", "PASS", "AGAINST", "NOT READABLE")) == FORM_1.format(x=2)
    assert m.statement(outcomes_of("PASS", "PASS", "PASS", "PASS")) == FORM_1.format(x=4)
    # Form 1 comes before every other form.
    assert m.statement(outcomes_of("PASS", "AGAINST", "AGAINST", "AGAINST")) == FORM_1.format(x=1)
    assert m.statement(outcomes_of("PASS", "NOT READABLE", "NOT READABLE", "NOT READABLE")) == FORM_1.format(x=1)


def test_statement_form_2_when_all_four_are_against() -> None:
    assert m.statement(outcomes_of("AGAINST", "AGAINST", "AGAINST", "AGAINST")) == FORM_2


def test_statement_form_3_when_all_four_are_not_readable() -> None:
    assert m.statement(outcomes_of("NOT READABLE", "NOT READABLE", "NOT READABLE", "NOT READABLE")) == FORM_3


def test_statement_form_4_otherwise_with_its_counts() -> None:
    got = m.statement(outcomes_of("AGAINST", "AGAINST", "UNRESOLVED", "NOT READABLE"))
    assert got == FORM_4.format(y=2, x=1, w=1)
    assert m.statement(outcomes_of("AGAINST", "AGAINST", "AGAINST", "UNRESOLVED")) == FORM_4.format(y=3, x=1, w=0)
    assert m.statement(outcomes_of("UNRESOLVED", "UNRESOLVED", "UNRESOLVED", "UNRESOLVED")) == FORM_4.format(
        y=0, x=4, w=0
    )
    assert m.statement(outcomes_of("AGAINST", "NOT READABLE", "NOT READABLE", "NOT READABLE")) == FORM_4.format(
        y=1, x=0, w=3
    )


def test_statement_refuses_a_wrong_set_of_outcomes() -> None:
    with pytest.raises(ValueError):
        m.statement({"dr2-l1-b25": "PASS"})
    with pytest.raises(ValueError):
        m.statement(outcomes_of("PASS", "PASS", "PASS", "MAYBE"))
    with pytest.raises(ValueError):
        m.statement({**outcomes_of("PASS", "PASS", "PASS", "PASS"), "dr2-l9-b99": "PASS"})
    with pytest.raises(ValueError):
        m.statement({"dr1-b1-1h": "PASS", "dr1-b5-1h": "PASS", "dr1-b1-4h": "PASS", "dr1-b5-4h": "PASS"})


# 13. Fake pulls for the run through the runner
#
# CHOICE: the builders of `test_sandbox_depth.py` and `test_sandbox_t1_bars.py` that the DR1 study tests import are
# written again here in the shortest form this study needs (the brief says to copy them and not to import a test file).

KLINE_HEADER = (
    "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore"
)
KLINE_COLUMNS = ("openTime", "open", "high", "low", "close", "volume", "quoteVolume", "trades", "takerBuyVolume")
EXPORT_NAMES = {
    "openTime": "t",
    "open": "o",
    "high": "h",
    "low": "l",
    "close": "c",
    "volume": "v",
    "quoteVolume": "qv",
    "trades": "n",
    "takerBuyVolume": "tbv",
}
DEPTH_HEADER = "timestamp,percentage,depth,notional"
Triple = tuple[int, float, float]


def hourly(seed: int, price: float, count: int, start_ms: int) -> pd.DataFrame:
    """Seeded hourly bars: every bar holds its own open and close in its range, volume is positive."""
    rng = np.random.default_rng(seed)
    close = price * np.exp(np.cumsum(rng.normal(0.0, 0.006, size=count)))
    opens = np.concatenate(([price], close[:-1]))
    high = np.maximum(opens, close) * np.exp(np.abs(rng.normal(0.0, 0.002, size=count)))
    low = np.minimum(opens, close) * np.exp(-np.abs(rng.normal(0.0, 0.002, size=count)))
    volume = rng.uniform(10.0, 1000.0, size=count)
    return pd.DataFrame(
        {
            "openTime": start_ms + np.arange(count, dtype=np.int64) * HOUR,
            "open": opens,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * close,
            "trades": np.full(count, 100.0),
            "takerBuyVolume": volume * 0.5,
        }
    )


def month_of(time_ms: int) -> str:
    return datetime.fromtimestamp(time_ms / 1000, tz=UTC).strftime("%Y-%m")


def write_zip(directory: Path, key: str, member: str, text: str) -> str:
    path = directory.joinpath("zips", *key.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(member, text)
    return f"{hashlib.sha256(path.read_bytes()).hexdigest()}  zips/{key}\n"


def finish_pull(
    directory: Path, dataset: str, entries: list[dict[str, Any]], manifest: list[dict[str, str]], sums: list[str]
) -> Path:
    plan = {"dataset": dataset, "historyEnd": HISTORY_END, "symbols": entries, "toMonth": "2026-10"}
    (directory / "plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    (directory / "manifest.jsonl").write_text("".join(json.dumps(row) + "\n" for row in manifest), encoding="utf-8")
    (directory / "SHA256SUMS").write_text("".join(sums), encoding="utf-8")
    return directory


def kline_line(row: tuple[Any, ...], step_ms: int) -> str:
    time_ms, open_, high, low, close, volume, quote, count, taker = row
    numbers = [repr(float(value)) for value in (open_, high, low, close, volume)]
    return ",".join(
        [
            str(int(time_ms)),
            *numbers,
            str(int(time_ms) + step_ms - 1),
            repr(float(quote)),
            repr(float(count)),
            repr(float(taker)),
            "0",
            "0",
        ]
    )


def build_kline_pull(directory: Path, frames: dict[str, pd.DataFrame]) -> Path:
    """A pulled `um-1h` folder: one monthly zip per coin and month, in CSV."""
    entries: list[dict[str, Any]] = []
    manifest: list[dict[str, str]] = []
    sums: list[str] = []
    directory.mkdir(parents=True, exist_ok=True)
    for symbol, frame in frames.items():
        months = frame["openTime"].map(month_of)
        grouped = list(frame.groupby(months, sort=True))
        entries.append({"symbol": symbol, "flags": [], "files": len(grouped)})
        for month, part in grouped:
            key = f"data/futures/um/monthly/klines/{symbol}/1h/{symbol}-1h-{month}.zip"
            rows = part[list(KLINE_COLUMNS)].itertuples(index=False, name=None)
            text = "\n".join([KLINE_HEADER, *(kline_line(row, HOUR) for row in rows)]) + "\n"
            sums.append(write_zip(directory, key, f"{symbol}-1h-{month}.csv", text))
            manifest.append({"key": key, "symbol": symbol, "period": month})
    return finish_pull(directory, "um-1h", entries, manifest, sums)


def settle_rows(start_ms: int, count: int) -> list[tuple[int, float]]:
    """`count` settlements from `start_ms`, one millisecond past its hour as the archive writes them."""
    return [(start_ms + k * 8 * HOUR + 1, 0.0001 * (1 if k % 5 else -1) * (1 + k % 3)) for k in range(count)]


def build_funding_pull(directory: Path, times: dict[str, list[tuple[int, float]]]) -> Path:
    header = "calc_time,funding_interval_hours,last_funding_rate"
    entries: list[dict[str, Any]] = []
    manifest: list[dict[str, str]] = []
    sums: list[str] = []
    directory.mkdir(parents=True, exist_ok=True)
    for symbol, rows in times.items():
        by_month: dict[str, list[str]] = {}
        for time_ms, rate in rows:
            by_month.setdefault(month_of(time_ms), []).append(f"{time_ms},8,{rate}")
        entries.append({"symbol": symbol, "flags": [], "files": len(by_month)})
        for month, lines in by_month.items():
            key = f"data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{month}.zip"
            text = "\n".join([header, *lines]) + "\n"
            sums.append(write_zip(directory, key, f"{symbol}-fundingRate-{month}.csv", text))
            manifest.append({"key": key, "symbol": symbol, "period": month})
    return finish_pull(directory, "um-funding", entries, manifest, sums)


def write_export(directory: Path, perp: dict[str, pd.DataFrame]) -> Path:
    """An export folder with `perp/<symbol>/1h.jsonl.gz` and `1d.jsonl.gz` (the 1d file is the aggregate of the 1h)."""
    files: list[dict[str, str]] = []
    for symbol, hourly_frame in perp.items():
        for timeframe in ("1h", "1d"):
            frame = hourly_frame if timeframe == "1h" else resample(hourly_frame, "1h", "1d")[0]
            relative = f"perp/{symbol}/{timeframe}.jsonl.gz"
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(path, "wt", encoding="utf-8") as handle:
                for row in frame.rename(columns=EXPORT_NAMES).to_dict("records"):
                    handle.write(json.dumps(row) + "\n")
            files.append({"path": relative, "sha256": r4_data.sha256_file(path)})
    manifest = {"datasetHash": r4_data.dataset_hash_of(files), "files": files}
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory


def make_world(root: Path, perp: dict[str, pd.DataFrame]) -> dict[str, Path]:
    """The export and the pulled folders `um-1h` and `um-funding` of a world whose perp bars are `perp`."""
    funding = {
        symbol: settle_rows(((int(frame["openTime"].iloc[0]) + 7 * HOUR) // (8 * HOUR)) * 8 * HOUR, 200)
        for symbol, frame in perp.items()
    }
    return {
        "research-p3c": write_export(root / "export", perp),
        "um-1h": build_kline_pull(root / "um-1h", perp),
        "um-funding": build_funding_pull(root / "um-funding", funding),
    }


def depth_levels(t_ms: int, levels: dict[int, float]) -> list[Triple]:
    return [(t_ms, float(pct), float(value)) for pct, value in levels.items()]


def depth_stamp(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%d %H:%M:%S")


def depth_text(rows: list[Triple]) -> str:
    lines = [DEPTH_HEADER] + [f"{depth_stamp(t)},{pct:.2f},1.0,{value!r}" for t, pct, value in rows]
    return "\n".join(lines) + "\n"


def make_depth_pull(root: Path, files: dict[tuple[str, str], list[Triple]]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    symbols = sorted({symbol for symbol, _day in files})
    plan = {
        "dataset": "um-bookdepth",
        "historyEnd": HISTORY_END,
        "dayRange": {"first": depth.FIRST_DAY, "last": depth.LAST_DAY},
        "symbols": [{"symbol": s, "flags": [], "files": sum(1 for k in files if k[0] == s)} for s in symbols],
    }
    (root / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    lines = []
    for (symbol, day), rows in files.items():
        key = f"{depth.KEY_PREFIX}{symbol}/{symbol}-bookDepth-{day}.zip"
        path = _zip_path(root, key)
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("data.csv", depth_text(rows))
        times = [t for t, _p, _v in rows]
        lines.append(
            json.dumps({"key": key, "symbol": symbol, "period": day, "firstTime": min(times), "lastTime": max(times)})
        )
    (root / "manifest.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


def write_sums(root: Path) -> None:
    lines = []
    for path in sorted((root / "zips").rglob("*.zip")):
        lines.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(root).as_posix()}\n")
    (root / "SHA256SUMS").write_text("".join(lines), encoding="utf-8")


def empty_slots() -> depth.CoinSlots:
    return depth.CoinSlots(
        start=np.empty(0, dtype=np.int64),
        snapshots=np.empty(0, dtype=np.int64),
        value={1: np.empty(0), 5: np.empty(0)},
        kept={1: np.empty(0, dtype=np.int64), 5: np.empty(0, dtype=np.int64)},
    )


# 14. The stop and one run through the runner


def test_a_depth_count_stops_the_study_before_any_bar_is_read(
    tmp_path: Path, test_seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {
        symbol: (
            depth.DepthFile(
                symbol=symbol, day="2023-01-01", key="key", path=tmp_path / "none.zip", first_time=None, last_time=None
            ),
        )
        for symbol in dr1.COINS
    }
    pull = depth.DepthPull(directory=tmp_path, files=files)

    def fake_load(_pull: depth.DepthPull, symbol: str) -> depth.CoinDepth:
        report = {"outOfDayRows": 1 if symbol == "BTCUSDT" else 0, "rows": 5}
        return depth.CoinDepth(symbol=symbol, slots=empty_slots(), report=report)

    def fail(*_args: object, **_kwargs: object) -> None:
        pytest.fail("a bar was read after a depth stop")

    monkeypatch.setattr(depth, "open_depth_pull", lambda _directory: pull)
    monkeypatch.setattr(depth, "load_coin", fake_load)
    monkeypatch.setattr(t1_bars, "load_coin_bars", fail)
    context = context_of(good_config(), tmp_path / "out")
    with pytest.raises(m.DepthStop, match="BTCUSDT: outOfDayRows 1"):
        m.run(context, m.plan(context))


def test_a_coin_with_no_depth_file_stops_the_study(
    tmp_path: Path, test_seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    noon = FIRST + 12 * HOUR
    files = {
        (symbol, "2023-01-01"): depth_levels(noon, {-5: 50.0, -1: 10.0, 1: 12.0, 5: 60.0}) for symbol in dr1.COINS[:-1]
    }
    root = make_depth_pull(tmp_path / "depth", files)

    def fail(*_args: object, **_kwargs: object) -> None:
        pytest.fail("a bar was read after a depth stop")

    monkeypatch.setattr(t1_bars, "load_coin_bars", fail)
    config = good_config()
    config["datasets"] = [{"id": name, "path": str(tmp_path / name), "kind": "sums"} for name in m.DATASET_IDS]
    config["datasets"][3]["path"] = str(root)
    context = context_of(config, tmp_path / "out")
    with pytest.raises(m.DepthStop, match="XRPUSDT: no depth file"):
        m.run(context, m.plan(context))


def test_run_refuses_planned_records_in_another_order(tmp_path: Path, test_seed: int) -> None:
    context = context_of(good_config(), tmp_path)
    planned = m.plan(context)
    with pytest.raises(ValueError):
        m.run(context, planned[::-1])
    with pytest.raises(ValueError):
        m.run(context, planned[:3])


def test_run_study_end_to_end_on_small_folders(tmp_path: Path, test_seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    # The registered count of resamples is covered by the tests of `score_series`. Here the run itself is the subject.
    monkeypatch.setattr(m, "RESAMPLES", 200)
    seeds = (44141, 44142, 44143, 44144, 44145, 44146, 44147, 44148, 44149, 44150)
    n_hours = 168  # seven days, 42 bars of 4h
    perp = {symbol: hourly(seeds[i], 10.0 * (i + 1), n_hours, FIRST) for i, symbol in enumerate(dr1.COINS)}
    paths = make_world(tmp_path / "world", perp)

    rng = np.random.default_rng(44151)
    files: dict[tuple[str, str], list[Triple]] = {}
    for symbol in dr1.COINS:
        for offset in range(7):
            day = f"2023-01-0{offset + 1}"
            rows: list[Triple] = []
            for slot in range(288):
                level = rng.uniform(1.0, 100.0, 4)
                rows.extend(
                    depth_levels(
                        FIRST + offset * DAY + slot * SLOT, {-5: level[0], -1: level[1], 1: level[2], 5: level[3]}
                    )
                )
            files[(symbol, day)] = rows
    depth_root = make_depth_pull(tmp_path / "depth", files)
    write_sums(depth_root)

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
        m,
        "sandbox.studies.dr2_depth_fade_banded",
        config,
        tmp_path / "out",
        revision_file=revision,
        now=lambda: FIXED_NOW,
    )

    assert [row["recordId"] for row in record.rows] == CELL_IDS
    assert all(row["kind"] == "trial" and row["status"] == "ok" for row in record.rows)
    logged = (tmp_path / "out" / runlog.RUNS_FILE).read_text(encoding="utf-8").splitlines()
    assert len(logged) == 4
    names = {path.name for path in record.run_dir.iterdir()}
    assert {f"dr2-daily-{cell_id}.csv" for cell_id in CELL_IDS} | {"dr2-result.json"} <= names
    assert {"report.md", "result.json"} <= names

    payload = json.loads((record.run_dir / "dr2-result.json").read_text(encoding="utf-8"))
    assert set(payload) == {"study", "statement", "cells", "panel", "listing", "readerReports", "gaps", "bars"}
    assert payload["study"] == "dr2-depth-fade-banded"
    assert list(payload["cells"]) == CELL_IDS
    # The daily series runs from the first day with a position to the last day of the grid, so seven days of bars
    # inside the two-year grid give more than 600 days and the cells are read. The outcome of each cell is formed here
    # again from the written figures by the words of the outcome table.
    outcomes: dict[str, str] = {}
    for cell_id in CELL_IDS:
        written = payload["cells"][cell_id]
        days = written["figures"]["days"]
        assert 600 <= days <= 731
        assert written["uncoveredShare"] is not None and written["noZShare"] is not None
        if written["uncoveredShare"] > 0.01 or written["noZShare"] > 0.05:
            outcomes[cell_id] = "NOT READABLE"
        elif written["net"]["low"] > 0.0 and written["netFree"]["low"] > 0.0:
            outcomes[cell_id] = "PASS"
        elif written["net"]["high"] < 0.0:
            outcomes[cell_id] = "AGAINST"
        else:
            outcomes[cell_id] = "UNRESOLVED"
    assert payload["statement"] == m.statement(outcomes)
    cell_keys = {
        "outcome",
        "net",
        "netFree",
        "uncoveredShare",
        "heldCoinDays",
        "uncoveredCoinDays",
        "coinBars",
        "noZ",
        "noZShare",
        "figures",
    }
    for cell_id in CELL_IDS:
        cell = payload["cells"][cell_id]
        assert set(cell) == cell_keys
        assert cell["outcome"] == outcomes[cell_id]
        assert set(cell["net"]) == {"mean", "low", "high"} == set(cell["netFree"])
        assert set(cell["figures"]) == set(m.FIGURE_NAMES)
    assert payload["cells"]["dr2-l1-b25"]["figures"]["days"] >= 1.0
    assert payload["cells"]["dr2-l1-b25"]["coinBars"] > 0
    assert payload["panel"]["bars"] == 730 * 6
    assert set(payload["panel"]) == {"bars", "badBars", "missing"}
    assert set(payload["listing"]) == set(dr1.COINS)
    assert set(payload["readerReports"]) == set(dr1.COINS)
    assert set(payload["gaps"]) == set(dr1.COINS)
    expected_bars = [
        {
            "timeframe": "4h",
            "symbol": symbol,
            "grid": 730 * 6,
            "bars": 42,
            "torn": 0,
            "without": 730 * 6 - 42,
            "spanned": 42,
            "droppedFlatWholeFrame": 0,
        }
        for symbol in dr1.COINS
    ]
    assert payload["bars"] == expected_bars

    report = (record.run_dir / "report.md").read_text(encoding="utf-8")
    assert m.HEADER_LINE in report
    assert payload["statement"] in report
    assert P_SENTENCE in report  # the first cell holds a series
    for cell_id in CELL_IDS:
        assert f"{cell_id}: {outcomes[cell_id]}. Mean of net " in report
    for header in (m.FIGURE_HEADER, dr1.LISTING_HEADER, m.LISTING_NOTE, dr1.BARS_HEADER, m.POWER_HEADER):
        assert header in report, header
    assert m.POWER_TABLE in report
    assert (
        report.index(m.FIGURE_HEADER)
        < report.index(dr1.LISTING_HEADER)
        < report.index(m.LISTING_NOTE)
        < report.index(dr1.BARS_HEADER)
        < report.index(m.POWER_HEADER)
    )
    assert "| 0.0 | 0.6% | 0.6% |" in report
    for name in m.FIGURE_NAMES:
        assert f"| {name} |" in report, name
    assert "| share of coin-bars without a z |" in report
    daily_lines = (record.run_dir / "dr2-daily-dr2-l1-b25.csv").read_text(encoding="utf-8").splitlines()
    assert daily_lines[0] == "day,gross,free,cost,funding,net,netFree"
    assert len(daily_lines) > 1
    assert daily_lines[1].startswith("2023-01-0")


# 15. Look-ahead cases


def test_the_look_ahead_cases_pass() -> None:
    cases = m.causal_cases(context_of(good_config(), Path("/nowhere")))
    assert [case.name for case in cases] == ["dr2-reading", "dr2-z", "dr2-book"]
    assert [len(case.frame) for case in cases] == [864, 700, 400]
    assert list(cases[0].frame.columns) == ["time", "value1", "value5", "present"]
    assert list(cases[1].frame.columns) == ["time", "reading", "bar"]
    assert list(cases[2].frame.columns) == [
        "time",
        *(f"{kind}_{i}" for i in range(6) for kind in ("open", "close", "z")),
    ]
    assert 0.8 < float(cases[0].frame["present"].mean()) < 0.97
    assert 0.03 < float(cases[1].frame["reading"].isna().mean()) < 0.2
    assert 0.0 < float((~cases[1].frame["bar"]).mean()) < 0.12
    assert all(0.03 < float(cases[2].frame[f"z_{i}"].isna().mean()) < 0.2 for i in range(6))
    assert causality.check_all(cases, seed=44109) == 3


def test_the_reading_builder_that_reads_the_slot_at_the_close_is_caught() -> None:
    case = m.causal_cases(context_of(good_config(), Path("/nowhere")))[0]
    leaking = CausalCase(name="dr2-reading-leak", build=lambda frame: m.build_readings(frame, SLOT), frame=case.frame)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(leaking, seed=44109)


def test_the_reading_builder_uses_the_latest_slot_up_to_the_row() -> None:
    frame = pd.DataFrame(
        {
            "time": FIRST + np.arange(24, dtype=np.int64) * SLOT,
            "value1": np.arange(24, dtype=np.float64),
            "value5": -np.arange(24, dtype=np.float64),
            "present": np.ones(24, dtype=bool),
        }
    )
    frame.loc[[5, 6], "present"] = False
    out = m.build_readings(frame)
    # The 4h bar that closes at s + 5 minutes reads the latest present slot that starts at or before s.
    assert out.loc[4, "reading1"] == 4.0 and out.loc[4, "reading5"] == -4.0
    assert out.loc[5, "reading1"] == 4.0
    assert out.loc[6, "reading1"] == 4.0
    assert out.loc[7, "reading1"] == 7.0
    assert out.loc[23, "reading1"] == 23.0
    assert out.index.equals(frame.index)


def test_the_z_builder_that_reads_the_next_bar_is_caught() -> None:
    case = m.causal_cases(context_of(good_config(), Path("/nowhere")))[1]
    leaking = CausalCase(name="dr2-z-leak", build=lambda frame: m.build_z(frame, 1), frame=case.frame)
    with pytest.raises(causality.CausalityError):
        causality.check_causal(leaking, seed=44109)


def test_the_z_builder_is_the_trailing_z_of_one_coin() -> None:
    case = m.causal_cases(context_of(good_config(), Path("/nowhere")))[1]
    frame = case.frame
    out = m.build_z(frame)
    expected = dr2_book.trailing_z(
        frame["reading"].to_numpy()[:, None], frame["bar"].to_numpy(dtype=bool)[:, None], window=60, min_samples=10
    )
    np.testing.assert_array_equal(out["z"].to_numpy(), expected[:, 0])
    assert out.index.equals(frame.index)
    assert np.isfinite(out["z"].to_numpy()).sum() > 400
    assert np.isnan(out["z"].to_numpy()[~frame["bar"].to_numpy(dtype=bool)]).all()


def test_the_book_builder_that_reads_three_rows_ahead_is_caught_in_a_target_or_weight_column() -> None:
    case = m.causal_cases(context_of(good_config(), Path("/nowhere")))[2]
    leaking = CausalCase(name="dr2-book-leak", build=lambda frame: m.build_book(frame, 3), frame=case.frame)
    with pytest.raises(causality.CausalityError) as caught:
        causality.check_causal(leaking, seed=44109)
    named = re.findall(r'column name="([^"]+)"', str(caught.value))
    if named:
        assert re.fullmatch(r"(target|weight)_\d", named[0]), named[0]
    # A variant that returns only the target and weight columns is caught too.
    reduced = CausalCase(
        name="dr2-book-leak-reduced",
        build=lambda frame: m.build_book(frame, 3).filter(regex=r"^(target|weight)_\d$"),
        frame=case.frame,
    )
    with pytest.raises(causality.CausalityError):
        causality.check_causal(reduced, seed=44109)
    clean = CausalCase(
        name="dr2-book-reduced",
        build=lambda frame: m.build_book(frame).filter(regex=r"^(target|weight)_\d$"),
        frame=case.frame,
    )
    causality.check_causal(clean, seed=44109)


def test_the_book_builder_returns_the_columns_the_brief_names() -> None:
    case = m.causal_cases(context_of(good_config(), Path("/nowhere")))[2]
    out = m.build_book(case.frame)
    expected = [f"{kind}_{i}" for kind in ("target", "weight", "fill", "no_z") for i in range(6)] + ["traded", "cost"]
    assert list(out.columns) == expected
    assert out.index.equals(case.frame.index)
    assert (out.filter(like="weight_").to_numpy() != 0.0).any()
    assert out.filter(like="fill_").to_numpy().any()


def test_a_z_that_is_not_yet_closed_does_not_decide_in_the_book_builder() -> None:
    # The row check cannot see a decision that uses the z of the row itself or of the row before, so this compares
    # frames. Everything up to and including row t0 must not change when every z from row t0 on is replaced.
    frame = m.causal_cases(context_of(good_config(), Path("/nowhere")))[2].frame
    rng = np.random.default_rng(44116)
    t0 = 200
    base = m.build_book(frame)
    later = frame.copy()
    for i in range(m.BOOK_COINS):
        later.loc[t0:, f"z_{i}"] = rng.normal(0.0, 1.0, len(frame) - t0)
    pd.testing.assert_frame_equal(base.iloc[: t0 + 1], m.build_book(later).iloc[: t0 + 1], check_exact=True)
    # The decision of row t0 does not use the z of row t0 - 1 (the lag is two bars, not one) and does use the z of
    # row t0 - 2.
    decided = [f"{kind}_{i}" for kind in ("target", "weight") for i in range(m.BOOK_COINS)]
    one_back = frame.copy()
    two_back = frame.copy()
    for i in range(m.BOOK_COINS):
        one_back.loc[t0 - 1, f"z_{i}"] = -frame.loc[t0 - 1, f"z_{i}"] + 0.5
        two_back.loc[t0 - 2, f"z_{i}"] = -frame.loc[t0 - 2, f"z_{i}"] + 0.5
    pd.testing.assert_series_equal(base.loc[t0, decided], m.build_book(one_back).loc[t0, decided], check_exact=True)
    assert np.isfinite(base.loc[t0, [f"target_{i}" for i in range(m.BOOK_COINS)]].to_numpy(dtype=float)).any()
    assert not base.loc[t0, decided].equals(m.build_book(two_back).loc[t0, decided])


# 16. The source


def _source_tree() -> tuple[str, ast.Module]:
    source = Path(m.__file__).read_text(encoding="utf-8")
    return source, ast.parse(source)


DR1_NAMES_ALLOWED = {
    "COINS",
    "FIRST_OPEN_MS",
    "END_MS",
    "DAY_MS",
    "DepthStop",
    "CoinMarket",
    "Market",
    "load_market",
    "Panel",
    "build_panel",
    "Coverage",
    "coverage",
    "Scored",
    "cell_outcome",
    "daily_fold",
    "bar_counts",
    "OUTCOME_NOT_READABLE",
    "OUTCOME_PASS",
    "OUTCOME_AGAINST",
    "OUTCOME_UNRESOLVED",
    "OUTCOME_CODE",
    "_years_of",
    "_finite_or_none",
    "_fmt",
    "_fmt_count",
    "_table",
    "_listing_section",
    "_bars_section",
}
DR1_NAMES_FORBIDDEN = {
    "BOOT_SEED",
    "_INDEX_CACHE",
    "_indices",
    "score_series",
    "run_cell",
    "cell_series",
    "run",
    "plan",
    "parse_config",
    "causal_cases",
    "statement",
}


def test_the_module_imports_exactly_the_modules_the_brief_names() -> None:
    _source, tree = _source_tree()
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            assert base != "sandbox.studies.dr1_depth_rank", "DR1's study is imported as a module, not by name"
            if base in ("sandbox", "r4", "sandbox.studies"):
                imported.update(f"{base}.{alias.name}" for alias in node.names)
            else:
                imported.add(base)
    imported.discard("__future__")
    assert imported == {
        "json",
        "math",
        "collections.abc",
        "dataclasses",
        "pathlib",
        "typing",
        "numpy",
        "pandas",
        "r4.costs",
        "r4.stats",
        "sandbox.depth",
        "sandbox.dr2_book",
        "sandbox.dr1_book",
        "sandbox.t1_bars",
        "sandbox.bars",
        "sandbox.causality",
        "sandbox.runner",
        "sandbox.studies.dr1_depth_rank",
    }
    for name in ("measures", "m1_atlas", "c1m_single", "book", "scan", "calibrate_dr1"):
        assert not any(item.split(".")[-1] == name for item in imported), name


def test_the_module_reads_only_the_named_attributes_of_the_dr1_modules() -> None:
    source, tree = _source_tree()
    read: dict[str, set[str]] = {"dr1": set(), "dr1_book": set(), "t1_bars": set()}
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in read:
            read[node.value.id].add(node.attr)
    assert read["dr1"] <= DR1_NAMES_ALLOWED
    assert not read["dr1"] & DR1_NAMES_FORBIDDEN
    assert read["dr1_book"] == {"DailySeries"}
    assert read["t1_bars"] == {"settlements"}
    for text in ("dr1.BOOT_SEED", "dr1._INDEX_CACHE", "dr1._indices", "dr1.score_series", "dr1.run_cell"):
        assert text not in source, text
    for text in ("dr1.cell_series", "dr1.run(", "dr1.plan", "dr1.parse_config", "dr1.causal_cases", "dr1.statement"):
        assert text not in source, text


def test_the_module_holds_its_seed_literals_and_reads_no_environment() -> None:
    source, _tree = _source_tree()
    assert "environ" not in source
    assert "getenv" not in source
    eight = set(re.findall(r"(?<![\w.])\d{8}(?![\w.])", source))
    five = set(re.findall(r"(?<![\w.])\d{5}(?![\w.])", source))
    assert eight == {"20270251"}
    assert five == {"44900", "44901", "44902"}


def test_no_cost_switch_reaches_the_book() -> None:
    _source, tree = _source_tree()
    assert list(inspect.signature(m.cell_series).parameters) == ["z", "band", "panel", "funding_by_coin"]
    assert list(inspect.signature(m.run_cell).parameters) == [
        "cell_id",
        "z",
        "band",
        "panel",
        "funding_by_coin",
        "verify_r4",
        "resamples",
    ]
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "run_book"
    ]
    assert len(calls) == 2  # the cell and the look-ahead case
    for call in calls:
        # No keyword, and nine positional arguments: the fee, the scale and the sleeve keep their defaults.
        assert call.keywords == []
        assert len(call.args) == 9
