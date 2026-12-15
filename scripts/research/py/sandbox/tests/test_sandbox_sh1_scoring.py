"""Tests for sandbox.sh1_scoring: the real pass of a line, funding, extras, years, the draws of both nulls, two views.

Small panels are drawn from seeds 45,300 to 45,399 only (each written as an integer literal at its call, or as a list
of that literal and a draw number). Short flow windows are used where a tb entry is scored, and hand frames where a
value is checked by hand. Every expectation is worked in a comment or computed by an independent plain loop.
"""

from __future__ import annotations

import ast
import dataclasses
import gc
import inspect
import math
import re
import weakref
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import sandbox
from sandbox import atlas, sh1_declaration, sh1_null, sh1_scoring, sh1_signals, surrogates, t1_cells, t1_signals
from sandbox.bars import BAR_COLUMNS, DAY_MS
from sandbox.studies import t1_time_series

STEP = sh1_scoring.STEP_MS
NEW_YEAR = 1_609_459_200_000  # 2021-01-01 00:00 UTC, a whole number of 5-minute steps
NEW_YEAR_STEPS = NEW_YEAR // STEP
STATE_FIELDS = ("defined", "long", "short", "exit_long", "exit_short")
LEVELS = (0.1, 0.5, 0.9)
REGISTERED = sh1_scoring.REGISTERED_NULL
SIGN = sh1_scoring.SIGN_NULL
ln = math.log


# Frames


def hand_frame(steps: list[int], open_: list[float], close: list[float]) -> pd.DataFrame:
    """Bars at the given 5-minute grid numbers. High and low are the larger and the smaller of open and close."""
    o = np.asarray(open_, dtype=np.float64)
    c = np.asarray(close, dtype=np.float64)
    n = len(o)
    return pd.DataFrame(
        {
            "openTime": np.asarray(steps, dtype=np.int64) * STEP,
            "open": o,
            "high": np.maximum(o, c),
            "low": np.minimum(o, c),
            "close": c,
            "volume": np.full(n, 10.0),
            "quoteVolume": np.full(n, 100.0),
            "trades": np.full(n, 5.0),
            "takerBuyVolume": np.full(n, 5.0),
        }
    )


def tiny(first: int = 0, n: int = 6) -> pd.DataFrame:
    steps = list(range(first, first + n))
    return hand_frame(steps, [100.0 + i for i in range(n)], [100.5 + i for i in range(n)])


def drawn_frame(rng: np.random.Generator, n: int, first_step: int = 1000, gaps: tuple[int, ...] = ()) -> pd.DataFrame:
    """A frame of n bars from a generator. Each row in `gaps` follows 3 missing bars. Every range is valid."""
    steps = np.ones(n, dtype=np.int64)
    steps[0] = 0
    for row in gaps:
        steps[row] += 3
    close = 100.0 * np.exp(np.cumsum(0.004 * rng.standard_normal(n)))
    open_ = np.concatenate(([100.0], close[:-1]))
    high = np.maximum(open_, close) * (1.0 + 0.002 * np.abs(rng.standard_normal(n)))
    low = np.minimum(open_, close) * (1.0 - 0.002 * np.abs(rng.standard_normal(n)))
    volume = rng.uniform(1.0, 10.0, n)
    taker = volume * rng.uniform(0.05, 0.95, n)
    return pd.DataFrame(
        {
            "openTime": (first_step + np.cumsum(steps)) * STEP,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * close,
            "trades": np.full(n, 10.0),
            "takerBuyVolume": taker,
        }
    )


def three_coin_panel() -> dict[str, pd.DataFrame]:
    """Three coins of 700 bars, in an order that is not the sorted one."""
    return {
        "SOLUSDT": drawn_frame(np.random.default_rng(45301), 700),
        "BTCUSDT": drawn_frame(np.random.default_rng(45302), 700),
        "ETHUSDT": drawn_frame(np.random.default_rng(45303), 700),
    }


PANEL_COSTS = {"SOLUSDT": 0.0009, "BTCUSDT": 0.0006, "ETHUSDT": 0.0007}


def draw_panel() -> dict[str, pd.DataFrame]:
    return {
        "SOLUSDT": drawn_frame(np.random.default_rng(45306), 500),
        "BTCUSDT": drawn_frame(np.random.default_rng(45307), 500),
        "ETHUSDT": drawn_frame(np.random.default_rng(45308), 500),
    }


DRAW_LINES = (
    sh1_declaration.cell_id("tsm3", "t3", 0),
    sh1_declaration.cell_id("don12", "s2tp4", 1),
    sh1_declaration.cell_id("zs48-2", "sig", 0),
    sh1_declaration.cell_id("tb1c", "t12", 0),
    sh1_declaration.cell_id("tb1f", "tr2", 1),
)
OFFSETS = np.array([3, 40, 77], dtype=np.int64)


def settle_frame(times: list[int] | np.ndarray, rates: list[float] | np.ndarray) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "settleTime": np.asarray(times, dtype=np.int64),
            "rate": np.asarray(rates, dtype=np.float64),
            "intervalHours": np.full(len(times), 8.0),
        }
    )


def assert_same_state(got: t1_signals.EntryState, want: t1_signals.EntryState) -> None:
    for name in STATE_FIELDS:
        a, b = getattr(got, name), getattr(want, name)
        assert a.dtype == bool
        assert a.shape == b.shape
        np.testing.assert_array_equal(a, b)
    assert got.first_defined == want.first_defined


def arrays_of(frame: pd.DataFrame) -> dict[str, np.ndarray]:
    return {
        "open_time": frame["openTime"].to_numpy(),
        "open": frame["open"].to_numpy(),
        "high": frame["high"].to_numpy(),
        "low": frame["low"].to_numpy(),
        "close": frame["close"].to_numpy(),
        "volume": frame["volume"].to_numpy(),
        "taker_buy": frame["takerBuyVolume"].to_numpy(),
    }


def direct_run(frame: pd.DataFrame, entry: str, exit_id: str, delay: int, cost: float) -> t1_cells.CellRun:
    """One coin's cell by the engine called directly, as the study brief's "Rules of one cell" says."""
    a = arrays_of(frame)
    unit = t1_signals.unit(a["high"], a["low"], a["close"])
    state = t1_signals.with_unit(t1_signals.entry_state(entry, a["high"], a["low"], a["close"]), unit)
    fresh_long, fresh_short = t1_signals.fresh(state)
    return t1_cells.run_cell(
        a["open"],
        a["high"],
        a["low"],
        a["close"],
        unit,
        state,
        fresh_long,
        fresh_short,
        sh1_declaration.exit_rule(exit_id),
        delay,
        cost,
        flip=sh1_declaration.flips(entry),
    )


def trade_rows(rows: list[tuple[int, int, int, float, float, str, bool]]) -> pd.DataFrame:
    """Trades as (sign, entryIdx, exitIdx, entryPrice, exitPrice, exitKind, intrabar), the columns the extras read."""
    return pd.DataFrame(
        {
            "sign": np.array([r[0] for r in rows], dtype=np.int8),
            "entryIdx": np.array([r[1] for r in rows], dtype=np.int64),
            "exitIdx": np.array([r[2] for r in rows], dtype=np.int64),
            "entryPrice": np.array([r[3] for r in rows], dtype=np.float64),
            "exitPrice": np.array([r[4] for r in rows], dtype=np.float64),
            "exitKind": np.array([r[5] for r in rows], dtype=object),
            "intrabar": np.array([r[6] for r in rows], dtype=bool),
        }
    )


# 1. Prepared: the constants, the refusals and the calendar


def test_01_constants_and_the_null_names() -> None:
    assert sh1_scoring.STEP_MS == 300_000
    assert sh1_scoring.SLOTS == 288 == DAY_MS // STEP
    assert sh1_scoring.TIMEFRAME == "5m"
    assert sh1_scoring.MARKING == "SANDBOX, exploration, no claim"
    assert sh1_scoring.SIGN_NULL == t1_time_series.SIGN_NULL_NAME == "joint-sign-flip"
    assert sh1_scoring.REGISTERED_NULL == sh1_null.NULL_NAME == "joint-sign-flip-keep-drift"
    assert sh1_scoring.DRAWS == sh1_declaration.N_NULL_DRAWS == 200
    assert sh1_scoring.SHIFT_OFFSETS == sh1_declaration.N_SHIFT_OFFSETS == 200
    assert sh1_scoring.LONG_HOLD_BARS == 48
    assert sh1_scoring.MAX_WORKERS == 6
    assert issubclass(sh1_scoring.ScoringError, ValueError)


def test_01b_prepared_accepts_a_good_panel_and_changes_nothing() -> None:
    bars = {"AAA": tiny(0), "BBB": tiny(2)}
    copies = {symbol: frame.copy() for symbol, frame in bars.items()}
    prep = sh1_scoring.Prepared(bars, {"AAA": 0.001, "BBB": 0.002})
    assert prep.symbols == ("AAA", "BBB")
    assert prep.total_bars == 12
    assert prep.costs == {"AAA": 0.001, "BBB": 0.002}
    assert prep.settlements is None
    for symbol, frame in bars.items():
        pd.testing.assert_frame_equal(frame, copies[symbol])


def test_01c_prepared_refuses_each_bad_input() -> None:
    good_costs = {"AAA": 0.001, "BBB": 0.002}

    def build(bars: object = None, costs: object = None, settlements: object = None) -> None:
        sh1_scoring.Prepared(
            {"AAA": tiny(0), "BBB": tiny(2)} if bars is None else bars,  # type: ignore[arg-type]
            good_costs if costs is None else costs,  # type: ignore[arg-type]
            settlements,  # type: ignore[arg-type]
        )

    build()  # the good inputs are accepted
    refused = sh1_scoring.ScoringError

    # The bars: a missing column, openTime not int64, not increasing, off the grid, under 2 rows, not a frame.
    with pytest.raises(refused):
        build(bars={"AAA": tiny(0).drop(columns=["takerBuyVolume"]), "BBB": tiny(2)})
    with pytest.raises(refused):
        build(bars={"AAA": tiny(0).assign(openTime=tiny(0)["openTime"].astype(np.float64)), "BBB": tiny(2)})
    repeated = tiny(0)
    repeated.loc[3, "openTime"] = repeated.loc[2, "openTime"]
    with pytest.raises(refused):
        build(bars={"AAA": repeated, "BBB": tiny(2)})
    backwards = tiny(0)
    backwards.loc[3, "openTime"] = backwards.loc[1, "openTime"]
    with pytest.raises(refused):
        build(bars={"AAA": backwards, "BBB": tiny(2)})
    with pytest.raises(refused):
        build(bars={"AAA": tiny(0).assign(openTime=tiny(0)["openTime"] + 1), "BBB": tiny(2)})
    with pytest.raises(refused):
        build(bars={"AAA": tiny(0).iloc[:1], "BBB": tiny(2)})
    with pytest.raises(refused):
        build(bars={"AAA": tiny(0).to_numpy(), "BBB": tiny(2)})
    with pytest.raises(refused):
        build(bars={"AAA": tiny(0).assign(close=0.0), "BBB": tiny(2)})
    with pytest.raises(refused):
        build(bars={})
    # Gate 93: a bar that closes after the end of exploration is refused, the last bar before it is accepted.
    last = sandbox.EXPLORE_END_MS // STEP - 1
    build(bars={"AAA": tiny(last - 5), "BBB": tiny(2)})
    with pytest.raises(refused):
        build(bars={"AAA": tiny(last - 4), "BBB": tiny(2)})

    # The costs: the coins of the bars exactly, each a finite number of at least 0.
    with pytest.raises(refused):
        build(costs={"AAA": 0.001})
    with pytest.raises(refused):
        build(costs={"AAA": 0.001, "BBB": 0.002, "CCC": 0.003})
    for bad in (-0.001, float("nan"), float("inf"), True, "0.001"):
        with pytest.raises(refused):
            build(costs={"AAA": 0.001, "BBB": bad})

    # The settlements: the same coins, settleTime int64 and strictly increasing, every rate finite.
    fine = {"AAA": settle_frame([STEP, 2 * STEP], [0.0001, 0.0002]), "BBB": settle_frame([STEP], [0.0001])}
    build(settlements=fine)
    with pytest.raises(refused):
        build(settlements={"AAA": fine["AAA"]})
    with pytest.raises(refused):
        build(settlements={**fine, "CCC": fine["BBB"]})
    with pytest.raises(refused):
        build(settlements={**fine, "AAA": fine["AAA"].assign(settleTime=fine["AAA"]["settleTime"].astype(np.float64))})
    with pytest.raises(refused):
        build(settlements={**fine, "AAA": settle_frame([STEP, STEP], [0.0001, 0.0002])})
    with pytest.raises(refused):
        build(settlements={**fine, "AAA": settle_frame([2 * STEP, STEP], [0.0001, 0.0002])})
    for bad_rate in (float("nan"), float("inf"), -float("inf")):
        with pytest.raises(refused):
            build(settlements={**fine, "AAA": settle_frame([STEP, 2 * STEP], [0.0001, bad_rate])})
    with pytest.raises(refused):
        build(settlements={**fine, "AAA": fine["AAA"].drop(columns=["rate"])})


def test_01d_the_common_calendar_by_hand() -> None:
    # A has bars at grid numbers 0, 1, 2, 3. B has 5, 6, 8 (grid number 7 is missing). B is listed first.
    one = hand_frame([0, 1, 2, 3], [100.0, 101.0, 102.0, 103.0], [101.0, 102.0, 103.0, 104.0])
    two = hand_frame([5, 6, 8], [50.0, 51.0, 52.0], [51.0, 52.0, 53.0])
    prep = sh1_scoring.Prepared({"B": two, "A": one}, {"A": 0.001, "B": 0.001})
    assert prep.calendar_start == 0
    assert prep.calendar_length == 9  # from grid number 0 to 8
    np.testing.assert_array_equal(prep.arrays["A"].positions, [0, 1, 2, 3])
    np.testing.assert_array_equal(prep.arrays["B"].positions, [5, 6, 8])
    # The first open of the coin listed first is not the start: C opens at 5 and 6, 7, 8, D at 3 and 4.
    late = hand_frame([5, 6, 7, 8], [10.0, 11.0, 12.0, 13.0], [11.0, 12.0, 13.0, 14.0])
    early = hand_frame([3, 4], [20.0, 21.0], [21.0, 22.0])
    prep2 = sh1_scoring.Prepared({"C": late, "D": early}, {"C": 0.001, "D": 0.001})
    assert prep2.calendar_start == 3 * STEP
    assert prep2.calendar_length == 6  # grid numbers 3 to 8
    np.testing.assert_array_equal(prep2.arrays["C"].positions, [2, 3, 4, 5])
    np.testing.assert_array_equal(prep2.arrays["D"].positions, [0, 1])


# 2. Signals: cached once, equal to the entry point bit for bit, released as the brief says


def reference_state(frame: pd.DataFrame, entry: str) -> tuple[t1_signals.EntryState, tuple[np.ndarray, np.ndarray]]:
    a = arrays_of(frame)
    raw = sh1_signals.entry_state(
        entry,
        a["open_time"],
        a["high"],
        a["low"],
        a["close"],
        a["volume"],
        a["taker_buy"],
        STEP,
        window=40,
        min_defined=20,
    )
    state = t1_signals.with_unit(raw, t1_signals.unit(a["high"], a["low"], a["close"]))
    return state, t1_signals.fresh(state)


def test_02_cached_signals_equal_the_entry_point_bit_for_bit() -> None:
    frame = drawn_frame(np.random.default_rng(45304), 600)
    prep = sh1_scoring.Prepared({"A": frame}, {"A": 0.0005}, window=40, min_defined=20)
    for entry in ("tsm3", "don12", "zs48-2", "tb1c", "tb1f", "tb12c"):
        want_state, want_fresh = reference_state(frame, entry)
        state, fresh_long, fresh_short = prep.signals("A", entry)
        assert_same_state(state, want_state)
        np.testing.assert_array_equal(fresh_long, want_fresh[0])
        np.testing.assert_array_equal(fresh_short, want_fresh[1])
        assert fresh_long.dtype == bool and fresh_short.dtype == bool
        # Not vacuous: the entry has triggers.
        assert fresh_long.any() or fresh_short.any(), entry
        # The second call gives the cached objects.
        assert prep.signals("A", entry)[0] is state


def test_02b_the_flow_pair_is_made_once_per_coin_and_k_and_release_keeps_it_while_needed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame = drawn_frame(np.random.default_rng(45304), 600)
    prep = sh1_scoring.Prepared({"A": frame}, {"A": 0.0005}, window=40, min_defined=20)
    # The spy is installed after the reference states are built: the entry point calls `flow_quantiles` itself.
    calls: list[int] = []
    real = sh1_signals.flow_quantiles

    def spy(*args: object, **kwargs: object) -> np.ndarray:
        calls.append(1)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(sh1_signals, "flow_quantiles", spy)
    prep.signals("A", "tb1c")
    prep.signals("A", "tb1f")  # the same coin and k: the pair is reused
    assert len(calls) == 1
    prep.signals("A", "tb12c")
    assert len(calls) == 2
    prep.signals("A", "tb12f")
    assert len(calls) == 2
    prep.signals("A", "tsm3")
    assert sorted(prep._signals) == [("A", "tb12c"), ("A", "tb12f"), ("A", "tb1c"), ("A", "tb1f"), ("A", "tsm3")]
    assert sorted(prep._flow) == [("A", 1), ("A", 12)]

    # The entry ids in the declared order: tb1c, tb12c, tb1f, tb12f. Both pairs are live from tb12c to tb1f.
    prep.release("tsm3", ("tb1c", "tb12c", "tb1f", "tb12f"))
    assert ("A", "tsm3") not in prep._signals
    assert sorted(prep._flow) == [("A", 1), ("A", 12)]
    prep.release("tb1c", ("tb12c", "tb1f", "tb12f"))
    assert ("A", "tb1c") not in prep._signals
    assert sorted(prep._flow) == [("A", 1), ("A", 12)]
    prep.release("tb12c", ("tb1f", "tb12f"))
    assert sorted(prep._flow) == [("A", 1), ("A", 12)]
    prep.release("tb1f", ("tb12f",))
    assert sorted(prep._flow) == [("A", 12)]
    prep.release("tb12f", ())
    assert prep._signals == {}
    assert prep._flow == {}
    # A released entry is made again on the next call.
    prep.signals("A", "tb1c")
    assert len(calls) == 3
    with pytest.raises(sh1_scoring.ScoringError):
        prep.release("ma10-50", ())
    with pytest.raises(sh1_scoring.ScoringError):
        prep.release("tsm3", "tb1c")  # a text and not a sequence of ids
    with pytest.raises(sh1_scoring.ScoringError):
        prep.signals("ZZZ", "tsm3")


# 3. score_line: the trades are the engine's, the figures are the pooled ones


def test_03_score_line_equals_the_engine_and_the_pooled_figures_bit_for_bit() -> None:
    bars = three_coin_panel()
    prep = sh1_scoring.Prepared(bars, PANEL_COSTS)
    for exit_id in ("t3", "s2sig", "tr2"):
        for delay in (0, 1):
            line_id = sh1_declaration.cell_id("tsm3", exit_id, delay)
            result = sh1_scoring.score_line(prep, line_id, offsets=OFFSETS)
            runs = {s: direct_run(bars[s], "tsm3", exit_id, delay, PANEL_COSTS[s]) for s in bars}
            returns = [
                t1_time_series._engine_returns(runs[s], bars[s]["openTime"].to_numpy(), PANEL_COSTS[s]) for s in bars
            ]
            pooled = atlas.pooled_per_bar(returns)
            assert result.record_id == line_id
            assert result.kind == "trial"
            assert list(result.trades) == list(bars)
            for symbol in bars:
                pd.testing.assert_frame_equal(result.trades[symbol], runs[symbol].trades)
            assert result.figure == pooled["gross"]
            assert result.net == pooled["net"]
            assert result.bars == pooled["bars"] == 2100
            assert result.trades_count == sum(len(run.trades) for run in runs.values())
            assert result.trades_count > 0, line_id
            assert result.extras["droppedEntries"] == float(sum(run.dropped_entries for run in runs.values()))
            assert result.extras["trades"] == float(result.trades_count)
            assert result.extras["longNetPerBar"] == pytest.approx(pooled["longNet"], rel=1e-12, abs=1e-15)
            assert result.extras["shortNetPerBar"] == pytest.approx(pooled["shortNet"], rel=1e-12, abs=1e-15)
            assert result.net_funding is None
            assert result.funding == {}
            assert all(row[4] is None and row[6] is None and row[8] is None for row in result.years)
            assert not set(sh1_scoring.FUNDING_EXTRA_KEYS) & set(result.extras)
            assert tuple(result.extras) == sh1_scoring.EXTRA_KEYS
            assert tuple(result.views) == sh1_scoring.VIEW_KEYS
            assert set(result.daily) == set(bars)
            assert all(int(result.daily[s]["bars"].sum()) == 700 for s in bars)


def test_03b_the_fields_of_a_line_result_and_the_refusals_of_score_line() -> None:
    assert [f.name for f in dataclasses.fields(sh1_scoring.LineResult)] == [
        "record_id",
        "kind",
        "bars",
        "figure",
        "net",
        "net_funding",
        "trades_count",
        "years",
        "extras",
        "views",
        "daily",
        "trades",
        "funding",
    ]
    bars = {"AAA": drawn_frame(np.random.default_rng(45305), 300)}
    prep = sh1_scoring.Prepared(bars, {"AAA": 0.0005})
    line_id = sh1_declaration.cell_id("tsm3", "t3", 0)
    result = sh1_scoring.score_line(prep, line_id, offsets=OFFSETS)
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.figure = 1.0  # type: ignore[misc]
    refused = sh1_scoring.ScoringError
    with pytest.raises(refused):
        sh1_scoring.score_line(prep, sh1_declaration.BASELINE_ID, offsets=OFFSETS)
    for bad in ("sh1-tsm3-t3-5m-f-d2", "sh1-ma10-50-t3-5m-f-d0", "t1-tsm3-t3-1h-f-d0", "", "sh1-tsm3-t10-5m-f-d0"):
        with pytest.raises(refused):
            sh1_scoring.score_line(prep, bad, offsets=OFFSETS)
    with pytest.raises(refused):
        sh1_scoring.score_line(prep, 7, offsets=OFFSETS)  # type: ignore[arg-type]
    for bad_offsets in (np.array([], dtype=np.int64), np.array([1.0, 2.0]), np.array([[1, 2]]), [1, 2]):
        with pytest.raises(refused):
            sh1_scoring.score_line(prep, line_id, offsets=bad_offsets)  # type: ignore[arg-type]


def test_03c_a_line_with_no_trade_has_a_figure_of_zero_and_no_per_trade_figure() -> None:
    bars = three_coin_panel()
    prep = sh1_scoring.Prepared(bars, PANEL_COSTS)  # the declared window of 2,016 bars: no quantile on 700 bars
    result = sh1_scoring.score_line(prep, sh1_declaration.cell_id("tb12c", "t3", 0), offsets=OFFSETS)
    assert result.trades_count == 0
    assert result.figure == 0.0
    assert result.net == 0.0
    assert result.extras["trades"] == 0.0
    assert result.extras["longTrades"] == 0.0
    assert result.extras["openAtEnd"] == 0.0
    assert result.extras["longGrossPerBar"] == 0.0
    for key in (
        "meanGrossPerTrade",
        "meanRoundTripCost",
        "meanNetPerTrade",
        "holdMedian",
        "holdP90",
        "holdShareAbove48",
    ):
        assert result.extras[key] is None, key
    for kind in t1_cells.EXIT_KINDS:
        assert result.extras[f"exitShare_{kind}"] is None
    assert all(len(frame) == 0 for frame in result.trades.values())


# 4. engine_returns is T1's, bit for bit


def test_04_engine_returns_equals_t1_on_three_runs() -> None:
    bars = three_coin_panel()
    for symbol, exit_id, delay in (("SOLUSDT", "t3", 0), ("BTCUSDT", "s2sig", 1), ("ETHUSDT", "tr2", 0)):
        run = direct_run(bars[symbol], "tsm3", exit_id, delay, PANEL_COSTS[symbol])
        times = bars[symbol]["openTime"].to_numpy()
        mine = sh1_scoring.engine_returns(run, times, PANEL_COSTS[symbol])
        theirs = t1_time_series._engine_returns(run, times, PANEL_COSTS[symbol])
        pd.testing.assert_frame_equal(mine, theirs, check_exact=True)
        assert len(run.trades) > 0


# 5. Funding


def funding_trades() -> pd.DataFrame:
    rows: list[tuple[int, int, int, str]] = [
        (1, 2, 4, "time"),  # a: settlements in (2S, 4S]: none (the one at 2S is the entry time, the next is after)
        (1, 1, 2, "time"),  # b: the settlement at 2S is at the exit time, charged
        (-1, 1, 5, "time"),  # c: 2S and 4.5S (a time that is not a bar), a short pays minus the sum
        (-1, 3, 5, "time"),  # d: 4.5S only
        (1, 7, 9, "end"),  # e: an end trade ends at the close of the last bar, 10S: the settlement at 10S is charged
        (1, 7, 9, "time"),  # f: the same bars as a time stop, which ends at 9S: not charged
        (1, 1, 9, "end"),  # g: 2S, 4.5S, 6S and 10S
    ]
    return pd.DataFrame(
        {
            "sign": np.array([r[0] for r in rows], dtype=np.int8),
            "entryIdx": np.array([r[1] for r in rows], dtype=np.int64),
            "exitIdx": np.array([r[2] for r in rows], dtype=np.int64),
            "exitKind": np.array([r[3] for r in rows], dtype=object),
        }
    )


FUNDING_OPEN_TIME = np.arange(10, dtype=np.int64) * STEP
FUNDING_SETTLE = np.array([2 * STEP, 4 * STEP + STEP // 2, 6 * STEP, 10 * STEP], dtype=np.int64)
FUNDING_RATE = np.array([0.001, 0.002, 0.004, 0.008])
FUNDING_EXPECTED = np.array([0.0, 0.001, -0.003, -0.002, 0.008, 0.0, 0.015])


def test_05_trade_charges_by_hand() -> None:
    charges = sh1_scoring.trade_charges(funding_trades(), FUNDING_OPEN_TIME, FUNDING_SETTLE, FUNDING_RATE)
    assert charges.dtype == np.float64
    np.testing.assert_allclose(charges, FUNDING_EXPECTED, rtol=0.0, atol=1e-15)
    # No settlement at all, and no trade at all.
    none = sh1_scoring.trade_charges(
        funding_trades(), FUNDING_OPEN_TIME, np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)
    )
    np.testing.assert_array_equal(none, np.zeros(7))
    assert (
        sh1_scoring.trade_charges(funding_trades().iloc[:0], FUNDING_OPEN_TIME, FUNDING_SETTLE, FUNDING_RATE).size == 0
    )
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.trade_charges(funding_trades(), FUNDING_OPEN_TIME, FUNDING_SETTLE, FUNDING_RATE[:3])


def test_05b_the_booking_on_the_exit_bar_by_side() -> None:
    charges = sh1_scoring.trade_charges(funding_trades(), FUNDING_OPEN_TIME, FUNDING_SETTLE, FUNDING_RATE)
    long_paid, short_paid = sh1_scoring.booked_funding(funding_trades(), charges, 10)
    # Long trades b (exit bar 2, 0.001), a (exit bar 4, 0), e, f and g (exit bar 9, 0.008 + 0 + 0.015).
    expected_long = np.zeros(10)
    expected_long[2] = 0.001
    expected_long[9] = 0.023
    # Short trades c and d both exit on bar 5: -0.003 and -0.002.
    expected_short = np.zeros(10)
    expected_short[5] = -0.005
    np.testing.assert_allclose(long_paid, expected_long, rtol=0.0, atol=1e-15)
    np.testing.assert_allclose(short_paid, expected_short, rtol=0.0, atol=1e-15)
    assert long_paid.shape == short_paid.shape == (10,)
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.booked_funding(funding_trades(), charges[:3], 10)
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.booked_funding(funding_trades(), charges, 9)  # an exit bar outside the bars
    zero_long, zero_short = sh1_scoring.booked_funding(funding_trades().iloc[:0], np.empty(0), 4)
    np.testing.assert_array_equal(zero_long, np.zeros(4))
    np.testing.assert_array_equal(zero_short, np.zeros(4))


def test_05c_the_yearly_split_by_hand_with_and_without_funding() -> None:
    # Two bars of 2020 (the last two 5-minute bars before the new year) and two of 2021.
    times = np.array([NEW_YEAR - 2 * STEP, NEW_YEAR - STEP, NEW_YEAR, NEW_YEAR + STEP], dtype=np.int64)
    gross = np.array([0.01, 0.02, 0.03, 0.05])
    cost = np.array([0.001, 0.0, 0.002, 0.0])
    long_net = np.array([0.009, 0.02, 0.0, 0.05])
    short_net = np.array([0.0, 0.0, 0.028, 0.0])  # long plus short is the net of every bar
    long_paid = np.array([0.0, 0.0005, 0.0, 0.001])
    short_paid = np.array([0.0, 0.0, 0.0004, 0.0])
    rows = sh1_scoring.year_rows(times, gross, cost, long_net, short_net, long_paid, short_paid)
    assert [row[0] for row in rows] == [2020, 2021]
    assert [row[1] for row in rows] == [2, 2]
    # 2020: gross (0.01 + 0.02) / 2, net (0.009 + 0.02) / 2, charges: long 0.0005 / 2, short 0.
    want_2020 = (2020, 2, 0.015, 0.0145, 0.0145 - 0.00025, 0.0145, 0.0145 - 0.00025, 0.0, 0.0)
    # 2021: gross 0.04, net (0.028 + 0.05) / 2, charges: long 0.001 / 2, short 0.0004 / 2.
    want_2021 = (2021, 2, 0.04, 0.039, 0.039 - 0.0005 - 0.0002, 0.025, 0.025 - 0.0005, 0.014, 0.014 - 0.0002)
    for got, want in zip(rows, (want_2020, want_2021), strict=True):
        assert got[:2] == want[:2]
        np.testing.assert_allclose(got[2:], want[2:], rtol=1e-12, atol=1e-15)
        # Long plus short is the whole, with and without funding.
        assert got[5] + got[7] == pytest.approx(got[3], rel=1e-12, abs=1e-15)
        assert got[6] + got[8] == pytest.approx(got[4], rel=1e-12, abs=1e-15)
    plain = sh1_scoring.year_rows(times, gross, cost, long_net, short_net)
    assert [(row[4], row[6], row[8]) for row in plain] == [(None, None, None)] * 2
    assert [row[:4] for row in plain] == [row[:4] for row in rows]
    assert [row[5] for row in plain] == [row[5] for row in rows]


def test_05d_charges_of_a_scored_line_equal_a_plain_loop_and_enter_the_funding_figures() -> None:
    bars = three_coin_panel()
    settlements = {}
    for index, symbol in enumerate(bars):
        # Every 96 bars from before the first bar, half a bar off the grid, with distinct rates.
        times = (np.arange(990, 1800, 96, dtype=np.int64) * STEP) + STEP // 2
        settlements[symbol] = settle_frame(times, 0.0001 * (1.0 + np.arange(len(times)) + index))
    prep = sh1_scoring.Prepared(bars, PANEL_COSTS, settlements)
    line_id = sh1_declaration.cell_id("tsm3", "t48", 0)
    result = sh1_scoring.score_line(prep, line_id, offsets=OFFSETS)
    plain = sh1_scoring.Prepared(bars, PANEL_COSTS)
    without = sh1_scoring.score_line(plain, line_id, offsets=OFFSETS)
    # The funding does not change the tested figure, the net figure or the trades.
    assert result.figure == without.figure
    assert result.net == without.net
    assert result.trades_count == without.trades_count > 0
    total = 0.0
    nonzero = 0
    for symbol in bars:
        trades = result.trades[symbol]
        times = bars[symbol]["openTime"].to_numpy()
        want = []
        for row in trades.itertuples():
            entry_time = int(times[row.entryIdx])
            exit_time = int(times[row.exitIdx]) + (STEP if row.exitKind == t1_cells.KIND_END else 0)
            paid = [
                rate
                for settle, rate in zip(settlements[symbol]["settleTime"], settlements[symbol]["rate"], strict=True)
                if entry_time < settle <= exit_time
            ]
            want.append(int(row.sign) * math.fsum(paid))
        np.testing.assert_allclose(result.funding[symbol], want, rtol=1e-12, atol=1e-15)
        nonzero += int((result.funding[symbol] != 0.0).sum())
        total += math.fsum(want)
    assert nonzero > 0
    assert result.net_funding == pytest.approx(result.net - total / result.bars, rel=1e-12, abs=1e-15)
    assert result.extras["fundingPerBar"] == pytest.approx(total / result.bars, rel=1e-12, abs=1e-15)
    assert result.extras["netFundingPerBar"] == pytest.approx(result.net_funding, rel=0.0, abs=1e-18)
    assert set(result.funding) == set(bars)


# 6. The baseline


def baseline_panel() -> dict[str, pd.DataFrame]:
    return {
        "A": hand_frame([10, 11, 12, 13, 14], [100.0, 102.0, 101.0, 103.0, 104.0], [101.0, 101.5, 102.5, 103.5, 106.0]),
        "B": hand_frame([11, 12, 13, 14], [50.0, 51.0, 49.0, 50.0], [50.5, 50.0, 49.5, 52.0]),
    }


def test_06_the_baseline_on_hand_frames() -> None:
    gross_a = [ln(102 / 100), ln(101 / 102), ln(103 / 101), ln(104 / 103), ln(106 / 104)]
    gross_b = [ln(51 / 50), ln(49 / 51), ln(50 / 49), ln(52 / 50)]
    sum_a, sum_b = sum(gross_a), sum(gross_b)
    assert sum_a == pytest.approx(ln(106 / 100))
    assert sum_b == pytest.approx(ln(52 / 50))
    settlements = {
        "A": settle_frame([12 * STEP, 15 * STEP], [0.0001, 0.0002]),  # both in (10S, 15S]
        "B": settle_frame([11 * STEP], [0.01]),  # at the entry time: not charged
    }
    prep = sh1_scoring.Prepared(baseline_panel(), {"A": 0.001, "B": 0.002}, settlements)
    offsets = np.array([1, 2], dtype=np.int64)
    result = sh1_scoring.score_baseline(prep, offsets=offsets)
    assert result.record_id == "sh1-baseline-5m" == sh1_declaration.BASELINE_ID
    assert result.kind == "control"
    assert result.bars == 9
    assert result.figure == pytest.approx((sum_a + sum_b) / 9, rel=1e-12)
    assert result.net == pytest.approx((sum_a + sum_b - 0.003) / 9, rel=1e-12)
    np.testing.assert_allclose(result.funding["A"], [0.0003], rtol=0.0, atol=1e-15)
    np.testing.assert_allclose(result.funding["B"], [0.0], rtol=0.0, atol=1e-15)
    assert result.net_funding == pytest.approx((sum_a + sum_b - 0.003 - 0.0003) / 9, rel=1e-12)
    assert result.trades_count == 2
    # The per bar returns, through the daily table (every bar is in UTC day 0): gross, the cost on the first bar only.
    daily_a = result.daily["A"]
    assert len(daily_a) == 1
    assert int(daily_a["day"].iloc[0]) == 0
    assert int(daily_a["bars"].iloc[0]) == 5
    assert float(daily_a["gross"].iloc[0]) == pytest.approx(sum_a, rel=1e-12)
    assert float(daily_a["cost"].iloc[0]) == 0.001
    assert float(daily_a["longNet"].iloc[0]) == pytest.approx(sum_a - 0.001, rel=1e-12)
    assert float(daily_a["shortNet"].iloc[0]) == 0.0
    assert float(result.daily["B"]["cost"].iloc[0]) == 0.002
    assert result.extras["longNetPerBar"] == pytest.approx(result.net, rel=1e-12)
    assert result.extras["shortNetPerBar"] == 0.0
    assert result.extras["shortGrossPerBar"] == 0.0
    assert result.extras["longGrossPerBar"] == pytest.approx(result.figure, rel=1e-12)
    assert result.extras["trades"] == 2.0
    assert result.extras["openAtEnd"] == 2.0
    assert result.extras["exitShare_end"] == 1.0
    assert result.extras["holdMedian"] == 4.5  # holds of 4 + 1 and 3 + 1 bars
    assert result.extras["meanNetPerTrade"] == pytest.approx((ln(106 / 100) + ln(52 / 50) - 0.003) / 2, rel=1e-12)
    # The trade row of A: the engine's columns and dtypes, and the values of the study brief.
    trade = result.trades["A"]
    assert list(trade.columns) == list(t1_cells.TRADE_COLUMNS)
    assert len(trade) == 1
    for name, dtype in t1_cells._TRADE_DTYPES.items():
        assert trade[name].dtype == np.dtype(dtype), name
    row = trade.iloc[0]
    assert row["sign"] == 1
    assert row["signalIdx"] == -1
    assert (row["entryIdx"], row["exitIdx"]) == (0, 4)
    assert (row["entryPrice"], row["exitPrice"]) == (100.0, 106.0)
    assert math.isnan(row["unit"]) and math.isnan(row["stopLevel"]) and math.isnan(row["targetLevel"])
    assert row["exitKind"] == t1_cells.KIND_END
    assert not row["intrabar"]
    assert row["exitSignalIdx"] == -1
    assert row["markedOpen"]
    assert not row["carried"]
    trade_b = result.trades["B"].iloc[0]
    assert (trade_b["entryIdx"], trade_b["exitIdx"], trade_b["entryPrice"], trade_b["exitPrice"]) == (0, 3, 50.0, 52.0)

    # The views with a position of +1 on every bar. The calendar has 5 positions (A on 0 to 4, B on 1 to 4), the path
    # figure is the figure itself (the path returns are the baseline's gross), the clock figure too (one bar a slot).
    path_b = [ln(51 / 50), ln(49 / 51), ln(50 / 49), ln(52 / 50)]
    path = (sum_a + sum_b) / 9
    # Offset 1 moves B's ones from positions 1 to 4 to 2, 3, 4 and 0 (no bar at 0): B loses its first return.
    # Offset 2 moves them to 3, 4, 0 and 1: B loses its second return, ln(49 / 51), which is negative.
    moved_1 = (sum_a + sum_b - path_b[0]) / 9
    moved_2 = (sum_a + sum_b - path_b[1]) / 9
    views = result.views
    assert views["pathFigure"] == pytest.approx(path, rel=1e-12)
    assert views["shiftMean"] == pytest.approx((moved_1 + moved_2) / 2, rel=1e-12)
    assert moved_1 < path < moved_2
    assert views["pShift"] == pytest.approx(2 / 3)  # one of two moved figures is at or above the path figure
    assert views["clockFigure"] == pytest.approx(path, rel=1e-12)
    assert views["grossMinusClock"] == pytest.approx(0.0, abs=1e-15)
    assert views["pathMinusClock"] == pytest.approx(0.0, abs=1e-15)
    # Without settlements every funding figure is None.
    plain = sh1_scoring.score_baseline(
        sh1_scoring.Prepared(baseline_panel(), {"A": 0.001, "B": 0.002}), offsets=offsets
    )
    assert plain.net_funding is None
    assert plain.funding == {}
    assert plain.net == result.net
    assert "fundingPerBar" not in plain.extras


# 7. The extras on hand trades


def test_07_extras_on_hand_trades() -> None:
    # Coin X (cost 0.001): holds of 47, 48, 49 and an intrabar stop of 10 + 1. Coin Y (cost 0.002): one end trade.
    trades_x = trade_rows(
        [
            (1, 0, 47, 100.0, 101.0, "time", False),
            (-1, 100, 148, 100.0, 99.0, "signal", False),
            (1, 200, 249, 100.0, 102.0, "time", False),
            (1, 300, 310, 100.0, 98.0, "stop", True),
        ]
    )
    trades_y = trade_rows([(-1, 5, 99, 100.0, 95.0, "end", False)])
    returns_x = pd.DataFrame(
        {
            "gross": [0.01, -0.02, 0.03, 0.0],
            "cost": [0.001, 0.0, 0.0, 0.0],
            "longNet": [0.009, 0.0, 0.03, 0.0],
            "shortNet": [0.0, -0.02, 0.0, 0.0],
        }
    )
    returns_y = pd.DataFrame(
        {"gross": [0.02, 0.0], "cost": [0.002, 0.0], "longNet": [0.0, 0.0], "shortNet": [0.018, 0.0]}
    )
    sides = [np.array([1, -1, 1, 0], dtype=np.int8), np.array([-1, 0], dtype=np.int8)]
    extras = sh1_scoring.line_extras([trades_x, trades_y], sides, [returns_x, returns_y], [0.001, 0.002], None, 6, 3)
    sum_gross = ln(1.01) - ln(0.99) + ln(1.02) + ln(0.98) - ln(0.95)
    approx = pytest.approx
    assert extras["trades"] == 5.0
    assert extras["longTrades"] == 3.0
    assert extras["shortTrades"] == 2.0
    assert extras["openAtEnd"] == 1.0
    assert extras["droppedEntries"] == 3.0
    assert extras["meanGrossPerTrade"] == approx(sum_gross / 5, rel=1e-12)
    # The cost of a round trip: twice the coin's cost of a side, four trades of X and one of Y.
    assert extras["meanRoundTripCost"] == approx((4 * 0.002 + 0.004) / 5, rel=1e-12)
    # The net per trade: two fills each for the four trades of X, the entry only for the end trade of Y.
    assert extras["meanNetPerTrade"] == approx((sum_gross - 4 * 2 * 0.001 - 0.002) / 5, rel=1e-12)
    # Holds in frame bars: 47, 48, 49, 10 + 1 (intrabar), 94 + 1 (end). Sorted 11, 47, 48, 49, 95.
    assert extras["holdMedian"] == 48.0
    assert extras["holdP90"] == approx(49.0 + 0.6 * (95.0 - 49.0), rel=1e-12)  # position 0.9 * 4 = 3.6
    assert extras["holdShareAbove48"] == 0.4  # 49 and 95 only: 47 and 48 are not above 48
    assert extras["exitShare_time"] == 0.4
    assert extras["exitShare_signal"] == 0.2
    assert extras["exitShare_stop"] == 0.2
    assert extras["exitShare_target"] == 0.0
    assert extras["exitShare_trail"] == 0.0
    assert extras["exitShare_end"] == 0.2
    # Per bar: gross on the bars held long is 0.01 + 0.03, on the bars held short -0.02 + 0.02.
    assert extras["longGrossPerBar"] == approx(0.04 / 6, rel=1e-12)
    assert extras["shortGrossPerBar"] == approx(0.0, abs=1e-15)
    assert extras["longNetPerBar"] == approx(0.039 / 6, rel=1e-12)
    assert extras["shortNetPerBar"] == approx(-0.002 / 6, rel=1e-12)
    assert not set(sh1_scoring.FUNDING_EXTRA_KEYS) & set(extras)
    assert tuple(extras) == sh1_scoring.EXTRA_KEYS

    # With the charges of each trade: the funding per bar and the net figure less it.
    charges = [np.array([0.001, -0.0005, 0.0, 0.002]), np.array([0.0003])]
    funded = sh1_scoring.line_extras([trades_x, trades_y], sides, [returns_x, returns_y], [0.001, 0.002], charges, 6, 3)
    assert funded["fundingPerBar"] == approx(0.0028 / 6, rel=1e-12)
    assert funded["netFundingPerBar"] == approx((0.037 - 0.0028) / 6, rel=1e-12)
    assert tuple(funded) == (*sh1_scoring.EXTRA_KEYS, *sh1_scoring.FUNDING_EXTRA_KEYS)
    for key in sh1_scoring.EXTRA_KEYS:
        assert funded[key] == extras[key]
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.line_extras([trades_x], sides, [returns_x, returns_y], [0.001], None, 6, 0)
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.line_extras([trades_x, trades_y], sides, [returns_x, returns_y], [0.001, 0.002], charges[:1], 6, 0)


# 8. Years


def year_panel() -> dict[str, pd.DataFrame]:
    first = NEW_YEAR_STEPS - 300  # 300 bars before the new year, then 300 after it
    return {
        "AAA": drawn_frame(np.random.default_rng(45309), 600, first_step=first),
        "BBB": drawn_frame(np.random.default_rng(45310), 600, first_step=first),
    }


def test_08_years_across_a_year_boundary() -> None:
    bars = year_panel()
    costs = {"AAA": 0.0008, "BBB": 0.0006}
    first = NEW_YEAR_STEPS - 300
    settlements = {
        symbol: settle_frame(
            np.arange(first - 5, first + 700, 96, dtype=np.int64) * STEP, 0.0001 * np.tile([1.0, -2.0], 5)[:8]
        )
        for symbol in bars
    }
    prep = sh1_scoring.Prepared(bars, costs, settlements)
    result = sh1_scoring.score_line(prep, sh1_declaration.cell_id("tsm3", "t3", 0), offsets=OFFSETS)
    years = result.years
    assert [row[0] for row in years] == [2020, 2021]
    assert [row[1] for row in years] == [600, 600]  # 300 bars of each coin in each year
    assert all(len(row) == len(sh1_scoring.YEAR_COLUMNS) for row in years)
    for row in years:
        year, count, gross, net, net_funding, long_net, long_funding, short_net, short_funding = row
        # Long plus short is the whole, in the tolerance of T1's own check (not an exact equality).
        assert long_net + short_net == pytest.approx(net, rel=1e-12, abs=1e-15), year
        assert long_funding + short_funding == pytest.approx(net_funding, rel=1e-12, abs=1e-15), year
        assert net < gross
    # The funding changes the net figure of a year, and the years add up to the whole.
    assert any(row[3] != row[4] for row in years)
    assert sum(row[1] * row[2] for row in years) / result.bars == pytest.approx(result.figure, rel=1e-12)
    assert sum(row[1] * row[3] for row in years) / result.bars == pytest.approx(result.net, rel=1e-12)
    assert sum(row[1] * row[4] for row in years) / result.bars == pytest.approx(result.net_funding, rel=1e-12)
    assert result.trades_count > 0


# 9. Draws


def test_09_draw_stream_and_the_surrogate_frames_of_both_nulls() -> None:
    assert sh1_scoring.draw_stream(45301, 7) == [45301, 7]
    for seed, draw in ((-1, 0), (1, -1), (True, 0), (1, 2.0), ("1", 0)):
        with pytest.raises(sh1_scoring.ScoringError):
            sh1_scoring.draw_stream(seed, draw)  # type: ignore[arg-type]
    bars = draw_panel()
    got = sh1_scoring.surrogate_frames(bars, REGISTERED, 45330, 3)
    want = sh1_null.joint_keep_drift_surrogates(dict(bars), STEP, np.random.default_rng([45330, 3]))
    assert list(got) == list(bars) == ["SOLUSDT", "BTCUSDT", "ETHUSDT"]  # the order of the bars, not the sorted one
    assert sorted(want) != list(bars)
    for symbol in bars:
        pd.testing.assert_frame_equal(got[symbol], want[symbol])
    got_sign = sh1_scoring.surrogate_frames(bars, SIGN, 45331, 2)
    want_sign = surrogates.joint_sign_surrogates(dict(bars), STEP, np.random.default_rng([45331, 2]))
    assert list(got_sign) == list(bars)
    for symbol in bars:
        pd.testing.assert_frame_equal(got_sign[symbol], want_sign[symbol])
    # Another seed or another draw gives other bars, and the real frames are not changed.
    other_seed = sh1_scoring.surrogate_frames(bars, REGISTERED, 45331, 3)
    other_draw = sh1_scoring.surrogate_frames(bars, REGISTERED, 45330, 4)
    assert not np.array_equal(other_seed["BTCUSDT"]["close"], got["BTCUSDT"]["close"])
    assert not np.array_equal(other_draw["BTCUSDT"]["close"], got["BTCUSDT"]["close"])
    real = draw_panel()
    for symbol in bars:
        pd.testing.assert_frame_equal(bars[symbol], real[symbol])
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.surrogate_frames(bars, "joint-block-shuffle", 45330, 0)


def draw_input() -> sh1_scoring.DrawInput:
    return sh1_scoring.DrawInput(
        bars=draw_panel(),
        costs=dict(PANEL_COSTS),
        lines=DRAW_LINES,
        window=40,
        min_defined=20,
        levels=LEVELS,
    )


def test_09b_a_draw_is_the_figures_of_the_lines_on_the_surrogate_bars_of_the_right_seed() -> None:
    inputs = draw_input()
    options = {"window": 40, "min_defined": 20}

    def figures_on(null: str, seed: int, draw: int) -> dict[str, tuple[float, int]]:
        frames = sh1_scoring.surrogate_frames(inputs.bars, null, seed, draw)
        return sh1_scoring.draw_figures(frames, inputs.costs, inputs.lines, **options)

    registered_task = sh1_scoring.DrawTask(REGISTERED, 3)
    sign_task = sh1_scoring.DrawTask(SIGN, 2)
    result = sh1_scoring.surrogate_draw(inputs, 45330, 45331, registered_task)
    right = figures_on(REGISTERED, 45330, 3)
    wrong = figures_on(REGISTERED, 45331, 3)  # the other seed: a swap of the two seeds would give this
    # Not vacuous: the lines trade, among them a `tb` line with a short flow window.
    assert any(count > 0 for _, count in right.values())
    assert set(result.figures) == set(result.trades) == set(DRAW_LINES)
    assert result.figures == {line: figure for line, (figure, _) in right.items()}
    assert result.trades == {line: count for line, (_, count) in right.items()}
    assert result.figures != {line: figure for line, (figure, _) in wrong.items()}
    result_sign = sh1_scoring.surrogate_draw(inputs, 45330, 45331, sign_task)
    right_sign = figures_on(SIGN, 45331, 2)
    wrong_sign = figures_on(SIGN, 45330, 2)
    assert any(count > 0 for _, count in right_sign.values())
    assert result_sign.figures == {line: figure for line, (figure, _) in right_sign.items()}
    assert result_sign.trades == {line: count for line, (_, count) in right_sign.items()}
    assert result_sign.figures != {line: figure for line, (figure, _) in wrong_sign.items()}
    assert all(math.isfinite(value) for value in result.figures.values())
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.surrogate_draw(inputs, 45330, 45331, sh1_scoring.DrawTask("joint-block-shuffle", 0))


def test_09c_draw_figures_on_the_real_bars_equal_the_real_pass_bit_for_bit() -> None:
    bars = draw_panel()
    options = {"window": 40, "min_defined": 20}
    figures = sh1_scoring.draw_figures(bars, PANEL_COSTS, DRAW_LINES, **options)
    prep = sh1_scoring.Prepared(bars, PANEL_COSTS, **options)
    scored = dict(sh1_scoring.score_real(prep, DRAW_LINES, offsets=OFFSETS, baseline=False))
    assert list(figures) == list(DRAW_LINES) == list(scored)
    for line_id in DRAW_LINES:
        assert figures[line_id] == (scored[line_id].figure, scored[line_id].trades_count), line_id
    assert any(count > 0 for _, count in figures.values())
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.draw_figures(bars, PANEL_COSTS, (DRAW_LINES[0], DRAW_LINES[0]), **options)
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.draw_figures(bars, PANEL_COSTS, (sh1_declaration.BASELINE_ID,), **options)


def test_09d_draw_tasks_and_the_mean_trade_count() -> None:
    tasks = sh1_scoring.draw_tasks(3)
    assert tasks == [
        sh1_scoring.DrawTask(REGISTERED, 0),
        sh1_scoring.DrawTask(REGISTERED, 1),
        sh1_scoring.DrawTask(REGISTERED, 2),
        sh1_scoring.DrawTask(SIGN, 0),
        sh1_scoring.DrawTask(SIGN, 1),
        sh1_scoring.DrawTask(SIGN, 2),
    ]
    assert len(sh1_scoring.draw_tasks()) == 400
    for bad in (0, -1, True, 2.5):
        with pytest.raises(sh1_scoring.ScoringError):
            sh1_scoring.draw_tasks(bad)  # type: ignore[arg-type]
    results = [
        sh1_scoring.DrawResult(figures={"x": 0.0}, trades={"x": 2}),
        sh1_scoring.DrawResult(figures={"x": 0.1}, trades={"x": 4}),
        sh1_scoring.DrawResult(figures={"x": -0.1}, trades={"x": 9}),
    ]
    assert sh1_scoring.mean_draw_trades(results, "x") == 5.0
    assert sh1_scoring.mean_draw_trades(results[:2], "x") == 3.0
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.mean_draw_trades([], "x")


def test_09e_run_draws_with_one_and_two_workers_agree_and_bad_workers_are_refused() -> None:
    panel = draw_panel()
    inputs = sh1_scoring.DrawInput(
        bars={"SOLUSDT": panel["SOLUSDT"], "BTCUSDT": panel["BTCUSDT"]},
        costs={"SOLUSDT": 0.0009, "BTCUSDT": 0.0006},
        lines=(sh1_declaration.cell_id("tsm3", "t3", 0), sh1_declaration.cell_id("don12", "t12", 1)),
    )
    one = sh1_scoring.run_draws(inputs, 45332, 45333, 1, draws=3)
    two = sh1_scoring.run_draws(inputs, 45332, 45333, 2, draws=3)
    assert list(one) == [REGISTERED, SIGN]
    assert [len(one[REGISTERED]), len(one[SIGN])] == [3, 3]
    assert one == two
    # The registered null and the sign null use their own seeds: draw 0 of each differs.
    assert one[REGISTERED][0] != one[SIGN][0]
    # A draw of the run is the draw taken alone.
    alone = sh1_scoring.surrogate_draw(inputs, 45332, 45333, sh1_scoring.DrawTask(SIGN, 1))
    assert one[SIGN][1] == alone
    for bad in (0, 7, -1, True, 1.5, "2"):
        with pytest.raises(sh1_scoring.ScoringError):
            sh1_scoring.run_draws(inputs, 45332, 45333, bad, draws=3)  # type: ignore[arg-type]


# 10. The shift view


def test_10_path_returns_by_hand() -> None:
    got = sh1_scoring.path_returns([100.0, 110.0, 99.0], [105.0, 100.0, 120.0])
    # Open to open for the first two bars, the last bar from its open to its close.
    np.testing.assert_allclose(got, [ln(110 / 100), ln(99 / 110), ln(120 / 99)], rtol=1e-12)
    np.testing.assert_allclose(sh1_scoring.path_returns([100.0], [110.0]), [ln(1.1)], rtol=1e-12)
    for bad in (([], []), ([100.0, 101.0], [100.0]), ([[100.0]], [[100.0]])):
        with pytest.raises(sh1_scoring.ScoringError):
            sh1_scoring.path_returns(*bad)


def test_10b_shift_figures_on_two_hand_coins() -> None:
    # A calendar of 4 days of 4 positions (16 positions). Coin A has a bar at every position and holds +1 on
    # positions 4 to 7, with the return 0.01 * (position + 1). Coin B has bars at positions 8 to 15 only and holds +1
    # on positions 8 to 11, with the returns 0.1 to 0.8.
    side_a = np.zeros(16, dtype=np.int8)
    side_a[4:8] = 1
    ret_a = 0.01 * np.arange(1, 17)
    side_b = np.array([1, 1, 1, 1, 0, 0, 0, 0], dtype=np.int8)
    ret_b = np.array([0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8])
    sides, rets = [side_a, side_b], [ret_a, ret_b]
    places = [np.arange(16, dtype=np.int64), np.arange(8, 16, dtype=np.int64)]
    offsets = np.array([0, 4, 8, 12, 20], dtype=np.int64)
    got = sh1_scoring.shift_figures(sides, rets, places, 16, 24, offsets)
    # Offset 0: A earns r5 + r6 + r7 + r8 = 0.05 + 0.06 + 0.07 + 0.08 = 0.26, B 0.1 + 0.2 + 0.3 + 0.4 = 1.0.
    # Offset 4 (one day): A's ones sit on 8 to 11, 0.09 + 0.10 + 0.11 + 0.12 = 0.42. B's on 12 to 15, 2.6.
    # Offset 8: A on 12 to 15, 0.13 + 0.14 + 0.15 + 0.16 = 0.58. B's ones wrap to positions 0 to 3, where B has no bar.
    # Offset 12: A's ones wrap to 0 to 3, 0.01 + 0.02 + 0.03 + 0.04 = 0.10. B's land on 4 to 7: no bar, nothing.
    # Offset 20 is offset 4 again (the roll wraps).
    expected = np.array([1.26, 3.02, 0.58, 0.10, 3.02]) / 24
    np.testing.assert_allclose(got, expected, rtol=1e-12)
    assert got.shape == (5,)
    # Offset 0 is the unmoved path's figure by the same formula: sum of side times return, over the pooled bars.
    unmoved = (float(np.dot(side_a, ret_a)) + float(np.dot(side_b, ret_b))) / 24
    assert got[0] == pytest.approx(unmoved, rel=1e-12)
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.shift_figures(sides, rets, [places[0], places[1] + 8], 16, 24, offsets)  # past the calendar
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.shift_figures(sides, rets[:1], places, 16, 24, offsets)
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.shift_figures(sides, rets, places, 16, 24, np.array([0.5, 1.5]))
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.shift_figures(sides, rets, places, 16, 0, offsets)


def test_10c_the_offsets_of_the_shift_view() -> None:
    # A calendar of 12 days of 4 positions, 5 offsets: whole days from 2 to 10, no repeat, in positions.
    got = sh1_scoring.shift_offsets(48, np.random.default_rng(45320), count=5, slots=4)
    direct = np.random.default_rng(45320).choice(np.arange(2, 11), size=5, replace=False) * 4
    np.testing.assert_array_equal(got, direct)
    assert got.dtype == np.int64
    assert len(set(got.tolist())) == 5
    assert all(8 <= value <= 40 and value % 4 == 0 for value in got.tolist())
    # With the defaults a day is 288 positions and there are 200 offsets.
    big = sh1_scoring.shift_offsets(300 * 288, np.random.default_rng(45321))
    assert big.shape == (200,)
    assert len(set(big.tolist())) == 200
    assert all(2 * 288 <= value <= 298 * 288 and value % 288 == 0 for value in big.tolist())
    # A calendar of 4 days has days - 3 = 1 offset to give: 5 are refused, 1 is not. A calendar of 8 days gives 5.
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.shift_offsets(16, np.random.default_rng(45322), count=5, slots=4)
    assert sh1_scoring.shift_offsets(16, np.random.default_rng(45322), count=1, slots=4).shape == (1,)
    assert sh1_scoring.shift_offsets(32, np.random.default_rng(45322), count=5, slots=4).shape == (5,)
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.shift_offsets(31, np.random.default_rng(45322), count=5, slots=4)  # 7 days, 4 offsets at most
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.shift_offsets(48, 45320, count=5, slots=4)  # type: ignore[arg-type]


def test_10d_p_shift_counts_ties_as_at_or_above() -> None:
    assert sh1_scoring.shift_p(0.5, np.array([0.5, 0.5, 0.2])) == 3 / 4  # two at or above, plus one, over 3 plus one
    assert sh1_scoring.shift_p(0.5, np.array([0.1, 0.2])) == 1 / 3
    assert sh1_scoring.shift_p(0.0, np.array([0.1, 0.2, 0.0, -0.1])) == 4 / 5
    assert sh1_scoring.shift_p(1.0, np.array([0.1] * 200)) == 1 / 201


# 11. Holding by the clock


def test_11_the_clock_figure_by_hand() -> None:
    step = DAY_MS // 4  # four slots a day
    # Coin A: 8 bars on grid numbers 0 to 7 (two days), the slot of bar k is k % 4.
    side_a = np.array([1, 1, 0, -1, 1, 0, 0, -1], dtype=np.int8)
    ret_a = np.array([0.01, 0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08])
    times_a = np.arange(8, dtype=np.int64) * step
    # Slot 0 (bars 0 and 4): pbar 1, r (0.01 + 0.05) / 2 = 0.03, share 2 / 8: 0.0075.
    # Slot 1 (bars 1 and 5): pbar 0.5, r 0.04, share 0.25: 0.005. Slot 2: pbar 0, nothing.
    # Slot 3 (bars 3 and 7): pbar -1, r 0.06, share 0.25: -0.015. Together -0.0025.
    # Coin B: 4 bars on grid numbers 2 to 5, one in each slot (2, 3, 0, 1), share 1 / 4 each.
    side_b = np.array([1, -1, 1, 1], dtype=np.int8)
    ret_b = np.array([0.10, 0.20, 0.30, 0.40])
    times_b = np.arange(2, 6, dtype=np.int64) * step
    # 0.25 * (1 * 0.10 - 1 * 0.20 + 1 * 0.30 + 1 * 0.40) = 0.15.
    got = sh1_scoring.clock_figure([side_a, side_b], [ret_a, ret_b], [times_a, times_b], 12, step=step, slots=4)
    assert got == pytest.approx((8 * -0.0025 + 4 * 0.15) / 12, rel=1e-12)
    alone = sh1_scoring.clock_figure([side_a], [ret_a], [times_a], 8, step=step, slots=4)
    assert alone == pytest.approx(-0.0025, rel=1e-12)
    # A slot with no bar contributes nothing: coin B alone, bars in slots 2, 3, 0 and 1 only.
    assert sh1_scoring.clock_figure([side_b], [ret_b], [times_b], 4, step=step, slots=4) == pytest.approx(0.15)
    # The defaults are the slot of the UTC day: a bar at 00:05 is slot 1 and one at 23:55 is slot 287.
    default = sh1_scoring.clock_figure(
        [np.array([1, 1], dtype=np.int8)],
        [np.array([0.02, 0.04])],
        [np.array([STEP, DAY_MS - STEP], dtype=np.int64)],
        2,
    )
    assert default == pytest.approx(0.5 * 0.02 * 1.0 + 0.5 * 0.04 * 1.0 + 0.0)  # two slots of share 1 / 2, pbar 1
    with pytest.raises(sh1_scoring.ScoringError):
        sh1_scoring.clock_figure([side_a], [ret_a[:3]], [times_a], 8, step=step, slots=4)


def test_11b_the_views_of_a_line_are_the_views_of_its_own_sides() -> None:
    bars = three_coin_panel()
    prep = sh1_scoring.Prepared(bars, PANEL_COSTS)
    line_id = sh1_declaration.cell_id("tsm3", "s2sig", 0)
    result = sh1_scoring.score_line(prep, line_id, offsets=OFFSETS)
    runs = [direct_run(bars[s], "tsm3", "s2sig", 0, PANEL_COSTS[s]) for s in bars]
    sides = [run.side for run in runs]
    paths = [sh1_scoring.path_returns(bars[s]["open"].to_numpy(), bars[s]["close"].to_numpy()) for s in bars]
    times = [bars[s]["openTime"].to_numpy() for s in bars]
    places = [prep.arrays[s].positions for s in bars]
    # The positions are the calendar's: the three coins start together, so position k is bar k.
    assert prep.calendar_length == 700
    for place in places:
        np.testing.assert_array_equal(place, np.arange(700))
    clock = sh1_scoring.clock_figure(sides, paths, times, 2100)
    shifted = sh1_scoring.shift_figures(sides, paths, places, 700, 2100, np.concatenate(([0], OFFSETS)))
    views = result.views
    assert views["clockFigure"] == pytest.approx(clock, rel=1e-12)
    assert views["pathFigure"] == pytest.approx(shifted[0], rel=1e-12)
    assert views["shiftMean"] == pytest.approx(float(shifted[1:].mean()), rel=1e-12)
    assert views["pShift"] == sh1_scoring.shift_p(float(shifted[0]), shifted[1:])
    assert views["grossMinusClock"] == pytest.approx(result.figure - clock, rel=1e-12, abs=1e-18)
    assert views["pathMinusClock"] == pytest.approx(views["pathFigure"] - clock, rel=1e-12, abs=1e-18)


# 12. score_real


REAL_LINES = (
    sh1_declaration.cell_id("tsm3", "t3", 0),
    sh1_declaration.cell_id("tsm3", "t12", 1),
    sh1_declaration.cell_id("don12", "t12", 0),
    sh1_declaration.cell_id("tb1c", "t3", 0),
    sh1_declaration.cell_id("tb1f", "t3", 0),
    sh1_declaration.cell_id("tb12c", "t3", 0),
)


def test_12_score_real_order_release_and_unchanged_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    bars = draw_panel()
    copies = {symbol: frame.copy() for symbol, frame in bars.items()}
    prep = sh1_scoring.Prepared(bars, PANEL_COSTS, window=40, min_defined=20)
    seen: list[str] = []
    calls: list[tuple[str, tuple[str, ...], int]] = []
    original = sh1_scoring.Prepared.release

    def spy(self: sh1_scoring.Prepared, entry_id: str, remaining: tuple[str, ...]) -> None:
        calls.append((entry_id, tuple(remaining), len(seen)))
        original(self, entry_id, remaining)

    monkeypatch.setattr(sh1_scoring.Prepared, "release", spy)
    scored = sh1_scoring.score_real(prep, REAL_LINES, offsets=OFFSETS)
    assert inspect.isgenerator(scored)
    for record_id, result in scored:
        assert result.record_id == record_id
        seen.append(record_id)
    assert seen == [*REAL_LINES, sh1_declaration.BASELINE_ID]
    # `release` is called once per entry, after its last line was yielded, with the entries still to come.
    assert calls == [
        ("tsm3", ("don12", "tb1c", "tb1f", "tb12c"), 2),
        ("don12", ("tb1c", "tb1f", "tb12c"), 3),
        ("tb1c", ("tb1f", "tb12c"), 4),
        ("tb1f", ("tb12c",), 5),
        ("tb12c", (), 6),
    ]
    assert prep._signals == {}
    assert prep._flow == {}
    for symbol, frame in bars.items():
        pd.testing.assert_frame_equal(frame, copies[symbol])
    # Without the baseline, and the refusals (raised when the generator is first advanced).
    assert [r for r, _ in sh1_scoring.score_real(prep, REAL_LINES[:2], offsets=OFFSETS, baseline=False)] == list(
        REAL_LINES[:2]
    )
    with pytest.raises(sh1_scoring.ScoringError):
        list(sh1_scoring.score_real(prep, (REAL_LINES[0], REAL_LINES[0]), offsets=OFFSETS))
    with pytest.raises(sh1_scoring.ScoringError):
        list(sh1_scoring.score_real(prep, (sh1_declaration.BASELINE_ID,), offsets=OFFSETS))
    with pytest.raises(sh1_scoring.ScoringError):
        list(sh1_scoring.score_real(prep, REAL_LINES[:1], offsets=np.array([1.0, 2.0])))  # type: ignore[arg-type]


def test_12b_the_generator_holds_no_reference_to_a_yielded_result() -> None:
    prep = sh1_scoring.Prepared(draw_panel(), PANEL_COSTS, window=40, min_defined=20)
    scored = sh1_scoring.score_real(prep, REAL_LINES[:3], offsets=OFFSETS, baseline=False)
    record_id, first = next(scored)
    assert record_id == REAL_LINES[0]
    reference = weakref.ref(first)
    del first
    gc.collect()
    # The generator is suspended at its yield and the caller holds nothing: the first result is gone.
    assert inspect.getgeneratorstate(scored) == inspect.GEN_SUSPENDED
    assert reference() is None
    record_id, second = next(scored)
    assert record_id == REAL_LINES[1]
    reference = weakref.ref(second)
    del second
    gc.collect()
    assert reference() is None
    assert [r for r, _ in scored] == [REAL_LINES[2]]


# 13. The sources

TESTS_DIR = Path(__file__).resolve().parent
MODULE_FILE = Path(sh1_scoring.__file__)
THIS_FILE = Path(__file__)
# Pieces are joined so that this file does not hold the text it looks for.
RNG_NAME = "default" + "_rng"
RNG_CALL = re.compile(RNG_NAME + r"\(([^()]*)\)")
RNG_SEED_ARGUMENT = re.compile(r"(45[3][0-9]{2})")
RNG_LIST_ARGUMENT = re.compile(r"\[\s*(45[3][0-9]{2})\s*,\s*([0-9]+)\s*\]")
RESERVED_SEEDS = re.compile(r"2027026[1-4]|51519[1]")
RESERVED_NAMES = re.compile(
    "|".join(name + "_SEED" for name in ("REGISTERED_NULL", "SIGN_NULL", "SHIFT_VIEW", "CAUSAL_CASES", "TIMING"))
)


def test_13_the_module_carries_the_marking_and_both_files_are_plain_ascii() -> None:
    assert sh1_scoring.__doc__ is not None
    assert "SANDBOX, exploration, no claim" in sh1_scoring.__doc__
    for path in (MODULE_FILE, THIS_FILE):
        source = path.read_text(encoding="utf-8")
        assert source.isascii(), path.name


def test_13b_no_reserved_seed_is_used_or_named_in_either_file() -> None:
    for path in (MODULE_FILE, THIS_FILE):
        source = path.read_text(encoding="utf-8")
        assert RESERVED_SEEDS.search(source) is None, path.name
        assert RESERVED_NAMES.search(source) is None, path.name


def test_13c_every_generator_in_this_file_has_a_test_seed_and_the_module_makes_one_only_in_surrogate_frames() -> None:
    source = THIS_FILE.read_text(encoding="utf-8")
    matches = list(RNG_CALL.finditer(source))
    openings = source.count(RNG_NAME + "(")
    assert openings == len(matches) >= 15
    plain = lists = 0
    for match in matches:
        argument = match.group(1).strip()
        if RNG_SEED_ARGUMENT.fullmatch(argument):
            plain += 1
            assert 45300 <= int(argument) <= 45399, argument
        else:
            found = RNG_LIST_ARGUMENT.fullmatch(argument)
            assert found is not None, argument
            assert 45300 <= int(found.group(1)) <= 45399, argument
            lists += 1
    assert plain > 0 and lists > 0
    assert plain + lists == openings
    # The module draws only in `surrogate_frames`, and its text holds the call once.
    module_source = MODULE_FILE.read_text(encoding="utf-8")
    assert module_source.count(RNG_NAME + "(") == 1
    tree = ast.parse(module_source)
    makers = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Call)
                    and getattr(inner.func, "attr", getattr(inner.func, "id", "")) == RNG_NAME
                ):
                    makers.append(node.name)
    assert makers == ["surrogate_frames"]
    # Every function that draws takes its seed or its generator as an argument.
    for name in ("surrogate_frames", "shift_offsets"):
        parameters = inspect.signature(getattr(sh1_scoring, name)).parameters
        assert "seed" in parameters or "rng" in parameters, name
    assert list(inspect.signature(sh1_scoring.run_draws).parameters)[:4] == [
        "inputs",
        "registered_seed",
        "sign_seed",
        "workers",
    ]


def test_13d_the_module_uses_the_declared_structures_and_not_a_copy_of_the_columns() -> None:
    assert tuple(BAR_COLUMNS)[0] == "openTime"
    assert tuple(sh1_scoring.YEAR_COLUMNS) == (
        "year",
        "bars",
        "gross",
        "net",
        "netFunding",
        "longNet",
        "longNetFunding",
        "shortNet",
        "shortNetFunding",
    )
    assert sh1_scoring.VIEW_KEYS == (
        "pathFigure",
        "shiftMean",
        "pShift",
        "clockFigure",
        "grossMinusClock",
        "pathMinusClock",
    )
    # The four functions of `sh1_signals` are called through the module attribute, so that a test can wrap them.
    module_source = MODULE_FILE.read_text(encoding="utf-8")
    assert "from sandbox.sh1_signals import" not in module_source
    for name in ("flow_share", "flow_quantiles", "flow_state", "entry_state"):
        assert f"sh1_signals.{name}(" in module_source, name
    assert TESTS_DIR.name == "tests"
