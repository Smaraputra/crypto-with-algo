"""Tests for sandbox.c1m_single: the single-coin part of the C1m cell engine.

Synthetic data only: ten-coin panels and signals drawn or written by hand here. No file under `data/`, no pull, no
network, nothing dated 2025-01-01 or later (the synthetic calendar starts on 2020-01-01 and runs at most 600 days).
The original code of M1 and the scan is imported here, through importlib, only to tie each copied helper to its source.
"""

from __future__ import annotations

import importlib
import math
from types import MappingProxyType
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from r4.stats import p_value
from sandbox import EXPLORE_END_MS, book, synth
from sandbox import c1m_declaration as decl
from sandbox import c1m_single as single
from sandbox.atlas import bar_returns, pooled_per_bar
from sandbox.bars import DAY_MS
from sandbox.c1m_features import Scores
from sandbox.measures import HOUR_MS, baseline_episodes, rule_trades
from sandbox.surrogates import BLOCK_BARS

m1 = importlib.import_module("sandbox.studies.m1_atlas")
scan = importlib.import_module("sandbox.scan")

SYMBOLS = tuple(
    sorted(
        (
            "BTCUSDT",
            "ETHUSDT",
            "BNBUSDT",
            "SOLUSDT",
            "XRPUSDT",
            "DOGEUSDT",
            "AVAXUSDT",
            "DOTUSDT",
            "LINKUSDT",
            "ADAUSDT",
        )
    )
)
COST = 0.001
SEED = decl.MODULE_SEED
FEW = 6


# Synthetic panels, signals and funding


def make_panel(
    n_days: int = 500, seed: int = 1, n_coins: int = 10, missing: tuple[tuple[int, int], ...] = ()
) -> book.Panel:
    """A panel of `n_coins` coins from 2020-01-01. `missing` lists (day index, coin index) pairs with no bar."""
    rng = np.random.default_rng(seed)
    close = 100.0 * np.exp(np.cumsum(rng.standard_normal((n_days, n_coins)) * 0.02, axis=0))
    opens = np.vstack([np.full((1, n_coins), 100.0), close[:-1]]) * np.exp(rng.normal(0.0, 0.003, (n_days, n_coins)))
    high = np.maximum(opens, close) * 1.01
    low = np.minimum(opens, close) * 0.99
    volume = 1000.0 + rng.random((n_days, n_coins)) * 10.0
    fields = {"open": opens, "high": high, "low": low, "close": close, "volume": volume, "quote_volume": volume * close}
    for day, coin in missing:
        for values in fields.values():
            values[day, coin] = np.nan
    return book.Panel(
        days=(synth.PANEL_START_DAY + np.arange(n_days, dtype=np.int64)) * book.DAY_MS,
        symbols=SYMBOLS[:n_coins],
        **fields,
    )


def scores_of(matrices: dict[tuple[str, int], np.ndarray], n_coins: int = 10) -> Scores:
    return Scores(MappingProxyType(matrices), np.zeros(n_coins, dtype=np.int64))


def noise(panel: book.Panel, seed: int, nan_share: float = 0.03) -> np.ndarray:
    """A float64 (days, coins) signal: standard normal, NaN on a share of days and where the coin has no bar."""
    rng = np.random.default_rng(seed)
    values = rng.standard_normal(panel.open.shape)
    values[rng.random(panel.open.shape) < nan_share] = np.nan
    return np.where(book.has_bar(panel), values, np.nan)


def funding_frames(panel: book.Panel, rate: float | None = None, seed: int = 5) -> dict[str, pd.DataFrame]:
    """Three settlements a day per coin (00:00, 08:00, 16:00) with a fixed rate or small noisy rates."""
    rng = np.random.default_rng(seed)
    out: dict[str, pd.DataFrame] = {}
    for symbol in panel.symbols:
        times = (panel.days[:, None] + np.array([0, 8, 16], dtype=np.int64)[None, :] * HOUR_MS).ravel()
        rates = np.full(len(times), rate) if rate is not None else rng.normal(0.00005, 0.0002, len(times))
        out[symbol] = pd.DataFrame({"time": times, "rate": rates, "intervalHours": np.full(len(times), 8.0)})
    return out


def costs_of(panel: book.Panel) -> dict[str, float]:
    return {symbol: COST for symbol in panel.symbols}


def cell(signal: str = "doi", L: int = 1, q: int = 80, direction: str = "follow", delay: int = 0) -> decl.C1mSingleCell:
    return decl.C1mSingleCell(signal, L, q, direction, delay)


def segment_of(panel: book.Panel, funding: dict[str, pd.DataFrame] | None = None) -> single.Segment:
    return single.prepare_segment(panel, funding if funding is not None else {}, costs_of(panel))


def loop_states(signal: np.ndarray, has_bar: np.ndarray, q: int, direction: str) -> np.ndarray:
    """The states by a plain loop over days and coins, with `numpy.percentile` on the finite values of each window."""
    t_len, n_coins = signal.shape
    out = np.zeros((t_len, n_coins), dtype=np.int8)
    for j in range(n_coins):
        for t in range(t_len):
            if not has_bar[t, j] or not np.isfinite(signal[t, j]):
                continue
            window = signal[max(0, t - 365) : t, j]
            window = window[np.isfinite(window)]
            if len(window) < 250:
                continue
            high = signal[t, j] >= np.percentile(window, q)
            low = signal[t, j] <= np.percentile(window, 100 - q)
            if high != low:
                out[t, j] = 1 if high else -1
    return out if direction == "follow" else -out


# 1. States


@pytest.mark.parametrize("q", [80, 90])
@pytest.mark.parametrize("direction", ["follow", "fade"])
def test_states_equal_an_independent_loop_for_q_80_and_90(q: int, direction: str) -> None:
    panel = make_panel(480, missing=((300, 2), (301, 2), (450, 7)))
    signal = noise(panel, 11)
    signal[400, 5] = 7.0  # a finite signal on a day with a bar, and a day without one below
    signal[300, 2] = 9.0  # the coin has no bar on this day: flat, whatever the signal says
    scores = scores_of({("doi", 1): signal})

    got = single.single_states(scores, panel, cell("doi", 1, q, direction), scores_panel=panel)

    assert got.dtype == np.int8
    assert got.shape == panel.open.shape
    expected = loop_states(signal, book.has_bar(panel), q, direction)
    np.testing.assert_array_equal(got, expected)
    assert got[300, 2] == 0
    assert np.abs(got).sum() > 100  # the comparison is not between two empty matrices
    assert (got == 1).any() and (got == -1).any()


def test_fade_is_the_mirror_of_follow() -> None:
    panel = make_panel(480)
    scores = scores_of({("taker", 7): noise(panel, 12)})
    follow = single.single_states(scores, panel, cell("taker", 7, 90, "follow"), scores_panel=panel)
    fade = single.single_states(scores, panel, cell("taker", 7, 90, "fade"), scores_panel=panel)
    np.testing.assert_array_equal(fade, -follow)
    assert np.abs(follow).sum() > 0


def test_a_days_own_value_never_enters_its_band_and_the_window_is_365_days() -> None:
    panel = make_panel(520)
    base = noise(panel, 13, nan_share=0.0)
    t0, j = 460, 3
    base[t0 - 365, j] = -1e9  # the oldest day of the window of t0: the lowest value
    high, low = single.percentile_bands(base, 90)

    own = base.copy()
    own[t0, j] = 1e9
    h_own, l_own = single.percentile_bands(own, 90)
    assert h_own[t0, j] == high[t0, j]
    assert l_own[t0, j] == low[t0, j]
    assert h_own[t0 + 1, j] != high[t0 + 1, j]  # the next day's window does hold it

    too_old = base.copy()
    too_old[t0 - 366, j] = 1e9
    h_old, _ = single.percentile_bands(too_old, 90)
    assert h_old[t0, j] == high[t0, j]  # day t - 366 is outside the window

    oldest = base.copy()
    oldest[t0 - 365, j] = 1e9
    h_oldest, _ = single.percentile_bands(oldest, 90)
    assert h_oldest[t0, j] != high[t0, j]  # day t - 365 is inside it


def test_exactly_249_finite_values_give_no_band_and_250_give_one() -> None:
    panel = make_panel(400, seed=2)
    signal = np.random.default_rng(14).standard_normal(panel.open.shape)
    signal[0:51, 0] = np.nan  # window of day 300 is days 0 to 299: 300 - 51 = 249 finite
    signal[0:50, 1] = np.nan  # 250 finite
    signal[15:131, 2] = np.nan  # window of day 380 is days 15 to 379 (365 values): 365 - 116 = 249 finite
    signal[15:130, 3] = np.nan  # 250 finite
    for t in (300, 380):
        signal[t, 0:4] = 1e6
    scores = scores_of({("oipx", 1): signal})

    high, _ = single.percentile_bands(signal, 80)
    states = single.single_states(scores, panel, cell("oipx", 1, 80, "follow"), scores_panel=panel)

    assert np.isnan(high[300, 0]) and np.isfinite(high[300, 1])
    assert np.isnan(high[380, 2]) and np.isfinite(high[380, 3])
    assert states[300, 0] == 0 and states[300, 1] == 1
    assert states[380, 2] == 0 and states[380, 3] == 1


@pytest.mark.parametrize("q", [80, 90])
def test_both_bands_true_gives_flat(q: int) -> None:
    panel = make_panel(400, seed=3)
    signal = np.random.default_rng(15).standard_normal(panel.open.shape)
    signal[:, 0] = 1.0  # a constant signal: both thresholds equal the value, so the value is HIGH and LOW at once
    scores = scores_of({("lsrTop", 1): signal})

    high, low = single.percentile_bands(signal, q)
    states = single.single_states(scores, panel, cell("lsrTop", 1, q, "follow"), scores_panel=panel)

    assert np.all(high[260:, 0] == 1.0) and np.all(low[260:, 0] == 1.0)
    assert not states[:, 0].any()
    assert states[:, 1].any()


def test_a_missing_signal_and_a_missing_bar_are_flat_and_the_old_state_is_not_carried() -> None:
    panel = make_panel(400, seed=4, missing=((350, 0),))
    signal = np.random.default_rng(16).standard_normal(panel.open.shape)
    signal[349:352, 0] = 1e6
    signal[349:352, 1] = 1e6
    signal[350, 1] = np.nan  # a missing signal between two extreme days
    scores = scores_of({("fund", 1): signal})

    states = single.single_states(scores, panel, cell("fund", 1, 80, "follow"), scores_panel=panel)

    assert list(states[349:352, 0]) == [1, 0, 1]  # no bar on day 350
    assert list(states[349:352, 1]) == [1, 0, 1]


def test_a_signal_of_the_wrong_shape_a_missing_signal_name_and_a_sealed_panel_are_refused() -> None:
    panel = make_panel(300)
    with pytest.raises(ValueError, match="shape"):
        single.single_states(scores_of({("fund", 1): np.zeros((10, 10))}), panel, cell("fund", 1), scores_panel=panel)
    with pytest.raises(ValueError, match="was not computed"):
        single.single_states(scores_of({("fund", 7): noise(panel, 1)}), panel, cell("fund", 1), scores_panel=panel)
    last_day_ms = EXPLORE_END_MS  # one day, the first of the sealed span
    sealed = book.Panel(
        days=np.array([last_day_ms - DAY_MS, last_day_ms], dtype=np.int64),
        symbols=("BTCUSDT",),
        open=np.full((2, 1), 100.0),
        high=np.full((2, 1), 101.0),
        low=np.full((2, 1), 99.0),
        close=np.full((2, 1), 100.5),
        volume=np.ones((2, 1)),
        quote_volume=np.ones((2, 1)),
    )
    with pytest.raises(ValueError, match="sealed"):
        single.prepare_segment(sealed, {}, {"BTCUSDT": COST})
    with pytest.raises(ValueError, match="sealed"):
        single.single_states(
            scores_of({("fund", 1): np.zeros((2, 1))}, 1), sealed, cell("fund", 1), scores_panel=sealed
        )


def test_a_coin_with_fewer_than_two_bars_is_refused() -> None:
    panel = make_panel(50, missing=tuple((d, 4) for d in range(1, 50)))
    with pytest.raises(ValueError, match="at least 2 bars"):
        single.prepare_segment(panel, {}, costs_of(panel))


# 2. Episodes and trades


HAND_OPEN = [100.0, 102.0, 101.0, 105.0, 107.0, 106.0, 104.0, 108.0, 110.0, 109.0]
HAND_CLOSE = [101.0, 101.0, 104.0, 106.0, 106.0, 105.0, 107.0, 109.0, 109.0, 111.0]
HAND_STATES = [0, 1, 1, 0, -1, -1, -1, 0, 1, 1]


def hand_panel() -> book.Panel:
    """Ten days of ten coins: coin 0 holds the hand prices above, the others are noise."""
    panel = make_panel(10, seed=21)
    opens, close = panel.open.copy(), panel.close.copy()
    opens[:, 0], close[:, 0] = HAND_OPEN, HAND_CLOSE
    high = np.maximum(opens, close) * 1.01
    low = np.minimum(opens, close) * 0.99
    return book.Panel(
        days=panel.days,
        symbols=panel.symbols,
        open=opens,
        high=high,
        low=low,
        close=close,
        volume=panel.volume,
        quote_volume=panel.quote_volume,
    )


def hand_states() -> np.ndarray:
    states = np.zeros((10, 10), dtype=np.int8)
    states[:, 0] = HAND_STATES
    return states


def test_episodes_are_the_maximal_runs_and_the_exit_signal_is_the_first_day_out_of_the_run() -> None:
    rows = np.arange(10, dtype=np.int64)
    # Runs on days 1-2 (long), 4-6 (short) and 8-9 (long, on at the panel's last day). The exit signal of the first
    # is day 3 and of the second day 7: `endIdx` is the row of that day, so `rule_trades` leaves at the open after it.
    expected = pd.DataFrame(
        {
            "sign": np.array([1, -1, 1], dtype=np.int64),
            "knownIdx": np.array([1, 4, 8], dtype=np.int64),
            "endIdx": np.array([3, 7, 9], dtype=np.int64),
            "complete": np.array([True, True, False]),
        }
    )
    got, skipped = single.episodes_from_states(np.array(HAND_STATES, dtype=np.int8), rows)
    pd.testing.assert_frame_equal(got, expected)
    assert skipped == 0
    # Adjacent runs of opposite signs are two episodes: the other sign's first day is the first run's exit signal.
    adjacent, _ = single.episodes_from_states(np.array([1, 1, -1, 0], dtype=np.int8), np.arange(4, dtype=np.int64))
    assert adjacent["sign"].tolist() == [1, -1]
    assert adjacent["knownIdx"].tolist() == [0, 2]
    assert adjacent["endIdx"].tolist() == [2, 3]
    assert adjacent["complete"].tolist() == [True, True]
    none, skipped_none = single.episodes_from_states(np.zeros(5, dtype=np.int8), np.arange(5, dtype=np.int64))
    assert len(none) == 0 and skipped_none == 0
    assert none.dtypes.astype(str).to_dict() == {
        "sign": "int64",
        "knownIdx": "int64",
        "endIdx": "int64",
        "complete": "bool",
    }


def test_a_run_to_the_panels_end_is_open_and_an_exit_signal_on_the_last_day_is_complete() -> None:
    rows = np.arange(4, dtype=np.int64)
    # A run that reaches the last day has not seen its exit signal: complete False, endIdx the row of its last day.
    open_run, _ = single.episodes_from_states(np.array([0, 1, 1, 1], dtype=np.int8), rows)
    assert open_run["knownIdx"].tolist() == [1] and open_run["endIdx"].tolist() == [3]
    assert open_run["complete"].tolist() == [False]
    # The exit signal is the last day: complete True, as M1 does for an episode closed on its last bar.
    closed, _ = single.episodes_from_states(np.array([0, 1, 1, 0], dtype=np.int8), rows)
    assert closed["knownIdx"].tolist() == [1] and closed["endIdx"].tolist() == [3]
    assert closed["complete"].tolist() == [True]
    # The fill of that exit is beyond the data: the trade is marked open at the last close, as for the open run.
    segment = segment_of(make_panel(4, seed=22))
    states = np.zeros((4, 10), dtype=np.int8)
    states[1:3, 0] = 1
    trades = single.line_from_states(segment, "end", states, 0).trades["ADAUSDT"]
    assert trades["entryIdx"].tolist() == [2] and trades["exitIdx"].tolist() == [3]
    assert trades["markedOpen"].tolist() == [True]
    frame = segment.frames["ADAUSDT"]
    assert trades["entryPrice"].tolist() == [frame["open"].iloc[2]]
    assert trades["exitPrice"].tolist() == [frame["close"].iloc[3]]


def test_a_day_with_no_bar_splits_a_run_and_the_rows_skip_it() -> None:
    row_of_day = np.array([0, 1, -1, 2, 3, 4], dtype=np.int64)  # the coin has no bar on day 2
    episodes, skipped = single.episodes_from_states(np.array([1, 1, 1, 1, 1, 0], dtype=np.int8), row_of_day)
    assert skipped == 0
    assert episodes["knownIdx"].tolist() == [0, 2]
    # The first run's exit signal day (day 2) has no bar: endIdx is the row of its last day (row 1), so the exit is
    # row 2, the first bar that exists. The second run's exit signal is day 5, row 4.
    assert episodes["endIdx"].tolist() == [1, 4]
    assert episodes["complete"].tolist() == [True, True]


def test_a_one_day_run_followed_by_a_day_with_no_bar_has_zero_exposure_and_is_not_a_trade() -> None:
    row_of_day = np.array([0, 1, -1, 2, 3], dtype=np.int64)
    # Day 1 alone is a run and day 2 has no bar: entered and left at the open of row 2 (day 3). Day 3 is a real run.
    episodes, skipped = single.episodes_from_states(np.array([0, 1, 0, 1, 0], dtype=np.int8), row_of_day)
    assert skipped == 1
    assert episodes["knownIdx"].tolist() == [2] and episodes["endIdx"].tolist() == [3]
    # The same through a line: no trade, no cost and the counter on the line.
    segment = segment_of(make_panel(12, seed=62, missing=((5, 0),)))
    states = np.zeros((12, 10), dtype=np.int8)
    states[4, 0] = 1  # day 4 only, and day 5 has no bar
    line = single.line_from_states(segment, "zero", states, 0)
    assert line.zero_exposure == 1 and line.n_trades == 0 and len(line.trades_frame) == 0
    assert line.cost == 0.0 and not line.series.cost.any()
    # A one-day run followed by a day with a bar is one row of exposure, not zero: entry row 7, exit row 8.
    states[4, 0] = 0
    states[7, 0] = 1
    kept = single.line_from_states(segment, "one", states, 0)
    assert kept.zero_exposure == 0 and kept.trades["ADAUSDT"]["entryIdx"].tolist() == [7]
    assert kept.trades["ADAUSDT"]["exitIdx"].tolist() == [8]


def expected_hand_trades(delay: int, cost: float) -> pd.DataFrame:
    """The trades of the hand states written out by hand, rows in the coin's own bar rows (one row a day)."""
    day = lambda k: (synth.PANEL_START_DAY + k) * DAY_MS  # noqa: E731
    if delay == 0:
        # The exit signal of the long on days 1-2 is day 3 (state 0), so it leaves at the open of day 4. The short on
        # days 4-6 has its exit signal on day 7, so it leaves at the open of day 8. The last long is on at the end.
        rows = [  # sign, known, end (the exit signal row), entry, exit, exit price, marked
            (1, 1, 3, 2, 4, HAND_OPEN[4], False),
            (-1, 4, 7, 5, 8, HAND_OPEN[8], False),
            (1, 8, 9, 9, 9, HAND_CLOSE[9], True),
        ]
    else:
        rows = [(1, 1, 3, 3, 5, HAND_OPEN[5], False), (-1, 4, 7, 6, 9, HAND_OPEN[9], False)]
    frame = pd.DataFrame(
        {
            "sign": np.array([r[0] for r in rows], dtype=np.int64),
            "signalIdx": np.array([r[1] for r in rows], dtype=np.int64),
            "exitSignalIdx": np.array([r[2] for r in rows], dtype=np.int64),
            "entryIdx": np.array([r[3] for r in rows], dtype=np.int64),
            "exitIdx": np.array([r[4] for r in rows], dtype=np.int64),
            "entryTime": np.array([day(r[3]) for r in rows], dtype=np.int64),
            "exitTime": np.array([day(r[4]) + (DAY_MS if r[6] else 0) for r in rows], dtype=np.int64),
            "entryPrice": np.array([HAND_OPEN[r[3]] for r in rows], dtype=np.float64),
            "exitPrice": np.array([r[5] for r in rows], dtype=np.float64),
            "gross": np.array([r[0] * math.log(r[5] / HAND_OPEN[r[3]]) for r in rows], dtype=np.float64),
            "markedOpen": np.array([r[6] for r in rows]),
            "year": np.full(len(rows), 2020, dtype=np.int64),
        }
    )
    return frame


@pytest.mark.parametrize("delay", [0, 1])
def test_the_trades_of_the_hand_states_are_the_expected_ones_by_hand(delay: int) -> None:
    segment = segment_of(hand_panel())
    line = single.line_from_states(segment, "hand", hand_states(), delay)
    expected = expected_hand_trades(delay, COST)

    pd.testing.assert_frame_equal(line.trades["ADAUSDT"], expected)
    # They are the trades of measures.rule_trades on the episodes written out by hand.
    episodes = pd.DataFrame(
        {
            "sign": np.array([1, -1, 1], dtype=np.int64),
            "knownIdx": np.array([1, 4, 8], dtype=np.int64),
            "endIdx": np.array([3, 7, 9], dtype=np.int64),
            "complete": np.array([True, True, False]),
        }
    )
    direct, dropped = rule_trades(episodes, segment.frames["ADAUSDT"], DAY_MS, delay=delay, mark_open_at_end=True)
    pd.testing.assert_frame_equal(line.trades["ADAUSDT"], direct)
    assert dropped == (1 if delay else 0)  # the open run's entry is a day past the last bar at delay 1
    # net per trade = gross - 2 cost, for every trade of the trades frame
    frame = line.trades_frame
    np.testing.assert_allclose(frame["net"].to_numpy(), expected["gross"].to_numpy() - 2.0 * COST, rtol=0, atol=1e-15)
    assert frame["symbol"].unique().tolist() == ["ADAUSDT"]
    assert line.n_trades == len(expected)
    assert line.open_at_end == (0 if delay else 1)
    assert line.mean_net_per_trade == pytest.approx(float((expected["gross"] - 2.0 * COST).mean()))
    assert not any(len(line.trades[s]) for s in SYMBOLS[1:])


def hand_series(delay: int) -> np.ndarray:
    """The expected day series of the hand states without funding, written out by hand: 1/10 of coin 0's net."""
    simple = [HAND_OPEN[k + 1] / HAND_OPEN[k] - 1.0 for k in range(9)] + [HAND_CLOSE[9] / HAND_OPEN[9] - 1.0]
    if delay == 0:
        # long held rows 2-3 (fills at the opens of rows 2 and 4), short rows 5-7 (fills at rows 5 and 8), a long held
        # at the last row and marked open there (entry and exit cost on row 9)
        position = [0, 0, 1, 1, 0, -1, -1, -1, 0, 1]
        cost = [0.0, 0.0, COST, 0.0, COST, COST, 0.0, 0.0, COST, 2.0 * COST]
    else:
        # long held rows 3-4 (fills at rows 3 and 5), short rows 6-8 (fills at rows 6 and 9)
        position = [0, 0, 0, 1, 1, 0, -1, -1, -1, 0]
        cost = [0.0, 0.0, 0.0, COST, 0.0, COST, COST, 0.0, 0.0, COST]
    return np.array([(p * s - c) / 10.0 for p, s, c in zip(position, simple, cost, strict=True)])


@pytest.mark.parametrize("delay", [0, 1])
def test_one_coin_long_nine_flat_the_day_sums_are_a_tenth_of_that_coins_net(delay: int) -> None:
    segment = segment_of(hand_panel())
    line = single.line_from_states(segment, "hand", hand_states(), delay)

    np.testing.assert_array_equal(line.series.days, hand_panel().days)
    np.testing.assert_allclose(line.series.net, hand_series(delay), rtol=0, atol=1e-15)
    np.testing.assert_allclose(line.series.net_ex_funding, hand_series(delay), rtol=0, atol=1e-15)
    assert not line.series.funding.any()  # funding unknown for every coin: nothing is charged
    # The nine flat coins contribute zero: their daily rows are all zero.
    flat = line.daily[line.daily["symbol"] != "ADAUSDT"]
    assert len(flat) == 90
    assert not flat[["gross", "cost", "net", "longNet", "shortNet"]].to_numpy().any()
    assert line.net == pytest.approx(float(hand_series(delay).sum()))
    assert line.funding == 0.0 and line.net_ex_funding == pytest.approx(line.net)


def test_funding_is_charged_by_the_settlements_utc_day_and_an_uncovered_trade_still_pays() -> None:
    panel = hand_panel()
    funding = funding_frames(panel, rate=1e-4)
    # The trades of delay 0: long from the open of day 2 to the open of day 4, short from day 5 to day 8 and a long
    # entered at the open of day 9 and marked open at the last close.
    line = single.line_from_states(segment_of(panel, funding), "hand", hand_states(), 0)
    day = lambda k: (synth.PANEL_START_DAY + k) * DAY_MS  # noqa: E731

    # Settlements in (entry, exit]: the first trade takes 08:00 and 16:00 of day 2, the three of day 3 and 00:00 of
    # day 4 (6 in all), the second 2 + 3 + 3 + 1 (9) and the last the 08:00 and 16:00 of day 9 (the file ends there).
    expected = np.zeros(10)
    for k, sign, count in ((2, 1, 2), (3, 1, 3), (4, 1, 1), (5, -1, 2), (6, -1, 3), (7, -1, 3), (8, -1, 1), (9, 1, 2)):
        expected[k] += sign * count * 1e-4
    assert line.series.days.tolist() == [day(k) for k in range(10)]
    np.testing.assert_allclose(line.series.funding, expected / 10.0, rtol=0, atol=1e-18)
    np.testing.assert_allclose(line.series.net, hand_series(0) - expected / 10.0, rtol=0, atol=1e-15)
    np.testing.assert_allclose(line.series.net_ex_funding, hand_series(0), rtol=0, atol=1e-15)
    settled = line.settled["ADAUSDT"]
    assert settled["covered"].tolist() == [True, True, False]  # the last trade ends a day past the last settlement
    assert settled["fundingPaid"].iloc[:2].tolist() == pytest.approx([6e-4, -9e-4])
    assert np.isnan(settled["fundingPaid"].iloc[2])
    assert line.covered == 2 and line.uncovered == 1
    assert line.funding_paid_per_trade == pytest.approx(-1.5e-4)  # (6e-4 - 9e-4) / 2
    assert line.funding == pytest.approx(float(expected.sum() / 10.0))


# 3. The two frames and the series against M1's writers and the scan


def random_line(
    seed: int = 31, n_days: int = 500, with_funding: bool = True
) -> tuple[single.Segment, single.SingleLine]:
    panel = make_panel(n_days, seed=seed, missing=((200, 1), (201, 1), (400, 6)))
    funding = funding_frames(panel) if with_funding else {}
    segment = segment_of(panel, funding)
    scores = scores_of({("doi", 1): noise(panel, seed + 1, 0.02)})
    return segment, single.real_line(segment, scores, cell("doi", 1, 80, "follow"), scores_panel=panel)


def pa_table(frame: pd.DataFrame, schema: pa.Schema) -> pa.Table:
    """The frame converted column by column as M1's writers convert theirs."""
    return pa.table(
        {field.name: pa.array(frame[field.name].to_numpy(), type=field.type) for field in schema}, schema=schema
    )


def assert_tables_equal(mine: pa.Table, theirs: pa.Table) -> None:
    """Same schema and same values column by column, a NaN equal to a NaN (an uncovered trade's `fundingPaid`)."""
    assert mine.schema.equals(theirs.schema)
    assert mine.num_rows == theirs.num_rows > 0
    for name in theirs.column_names:
        np.testing.assert_array_equal(mine[name].to_numpy(), theirs[name].to_numpy(), err_msg=name)


def test_the_two_frames_have_the_columns_dtypes_and_values_of_m1s_writers() -> None:
    segment, line = random_line()
    returns = {s: bar_returns(line.trades[s], segment.frames[s], segment.costs[s]) for s in segment.symbols}

    assert line.n_trades > 20
    assert list(line.daily.columns) == [field.name for field in m1.DAILY_SCHEMA]
    assert list(line.trades_frame.columns) == [field.name for field in m1.TRADES_SCHEMA]
    assert tuple(line.daily.columns) == single.DAILY_COLUMNS
    assert tuple(line.trades_frame.columns) == single.TRADES_COLUMNS
    kinds = {pa.string(): "str", pa.int64(): "int64", pa.int32(): "int32", pa.float64(): "float64", pa.bool_(): "bool"}
    for frame, schema in ((line.daily, m1.DAILY_SCHEMA), (line.trades_frame, m1.TRADES_SCHEMA)):
        assert {f.name: str(frame[f.name].dtype) for f in schema} == {f.name: kinds[f.type] for f in schema}
    assert line.daily["recordId"].unique().tolist() == [line.line_id]
    assert line.trades_frame["recordId"].unique().tolist() == [line.line_id]

    # The values: M1's own writers on the same trades, bar returns and funding, converted the same way.
    daily_m1 = m1._daily_table(line.line_id, "perp", "1d", returns)
    trades_m1 = m1._trades_table(line.line_id, "perp", "1d", line.trades, line.settled, segment.costs)
    assert_tables_equal(pa_table(line.daily, m1.DAILY_SCHEMA), daily_m1)
    assert_tables_equal(pa_table(line.trades_frame, m1.TRADES_SCHEMA), trades_m1)
    assert set(line.daily["era"]) == {"perp"} and set(line.daily["timeframe"]) == {"1d"}


def test_the_scans_m1_builder_reads_the_two_frames_and_gets_the_same_series() -> None:
    segment, line = random_line(seed=32)
    first = {s: int(segment.frames[s]["openTime"].iloc[0]) for s in segment.symbols}
    last = {s: int(segment.frames[s]["openTime"].iloc[-1]) + DAY_MS for s in segment.symbols}
    funding = {s: segment.funding[s] for s in segment.symbols}

    built = scan.build_series(
        line.line_id,
        segment.frames,
        segment.costs,
        funding,
        line.trades_frame,
        line.daily,
        DAY_MS,
        {s: (first[s], last[s]) for s in segment.symbols},
    )

    np.testing.assert_array_equal(built.days, line.series.days)
    np.testing.assert_allclose(built.values, line.series.net, rtol=1e-12, atol=1e-15)
    np.testing.assert_allclose(built.drift_free, line.series.net_free, rtol=1e-12, atol=1e-15)
    assert np.abs(line.series.net).sum() > 0


def test_the_copied_helpers_equal_their_originals() -> None:
    segment, line = random_line(seed=33)
    # _cost for the ten signal coins
    for symbol in SYMBOLS:
        assert single._cost(symbol) == m1._cost(symbol)
    # _daily_of on a real set of per bar returns
    symbol = "BTCUSDT"
    returns = bar_returns(line.trades[symbol], segment.frames[symbol], segment.costs[symbol])
    pd.testing.assert_frame_equal(single._daily_of(returns), m1._daily_of(returns), check_exact=True)
    # the settlement charges on every coin's trades
    for s in segment.symbols:
        ours_time, ours_charge = single._settlement_charges(line.trades[s], segment.funding[s])
        theirs = scan.settlement_charges(line.trades[s], segment.funding[s])
        np.testing.assert_array_equal(ours_time, theirs.time)
        np.testing.assert_array_equal(ours_charge, theirs.charge)
    assert sum(len(t) for t in line.trades.values()) > 20
    # the seed layout of M1
    assert single.ERA_CODE == m1.ERA_CODES["perp"]
    assert single.TIMEFRAME_CODE == m1.TIMEFRAME_CODES["1d"]
    assert single.SIGN_SEED_TAG == m1.SIGN_SEED_TAG
    assert single.NULL_NAME == m1.NULL_NAME and single.SIGN_NULL_NAME == m1.SIGN_NULL_NAME
    assert single.NULLS == m1.NULLS
    # the block length of the 1d shuffle comes from the surrogates module
    assert BLOCK_BARS["1d"] == 5


# 4. The nulls


def test_each_null_has_the_seed_layout_of_m1(monkeypatch: pytest.MonkeyPatch) -> None:
    segment = segment_of(make_panel(60, seed=41))
    states: dict[str, Any] = {}

    def spy(name: str, real: Any) -> Any:
        def wrapper(*args: Any) -> Any:
            states[name] = args[-1].bit_generator.state
            return real(*args)

        return wrapper

    monkeypatch.setattr(single, "joint_surrogates", spy("shuffle", single.joint_surrogates))
    monkeypatch.setattr(single, "joint_sign_surrogates", spy("sign", single.joint_sign_surrogates))

    single.surrogate_frames(segment.frames, single.NULL_NAME, 3)
    single.surrogate_frames(segment.frames, single.SIGN_NULL_NAME, 3)

    # Era code 0 (perp), timeframe code 2 (1d), draw 3. The sign draw adds a fifth number.
    assert states["shuffle"] == np.random.default_rng([SEED, 0, 2, 3]).bit_generator.state
    assert states["sign"] == np.random.default_rng([SEED, 0, 2, 3, 1]).bit_generator.state
    with pytest.raises(ValueError, match="unknown null"):
        single.surrogate_frames(segment.frames, "joint-nothing", 0)


@pytest.mark.parametrize("null", list(single.NULLS))
@pytest.mark.parametrize("draw", [0, 3])
def test_the_draws_are_the_surrogates_of_m1_for_the_same_stream(null: str, draw: int) -> None:
    panel = make_panel(320, seed=42, n_coins=3, missing=((100, 1), (101, 1), (250, 2)))
    segment = segment_of(panel)
    surrogate = single.surrogate_frames(segment.frames, null, draw, SEED)

    # M1's own draw runs its baseline rule on the same surrogate bars: the same net per bar proves the same bars.
    inputs = {("perp", "1d"): m1.EraInput(bars=segment.frames, costs=segment.costs)}
    theirs = m1.surrogate_draw(inputs, SEED, m1.DrawTask("perp", "1d", draw, False, null))
    returns = []
    for symbol, bars in surrogate.items():
        trades, _ = rule_trades(baseline_episodes(bars), bars, DAY_MS, delay=0, mark_open_at_end=True)
        returns.append(bar_returns(trades, bars, segment.costs[symbol]))
    mine = pooled_per_bar(returns)["net"]

    assert mine == theirs.nets[m1.Rule(m1.BASELINE, 0, 0)]
    real = pooled_per_bar(
        [
            bar_returns(
                rule_trades(baseline_episodes(f), f, DAY_MS, delay=0, mark_open_at_end=True)[0], f, segment.costs[s]
            )
            for s, f in segment.frames.items()
        ]
    )["net"]
    assert mine != real  # the surrogate is not the real series
    # a sign draw keeps every coin's length (the shorter shuffle with a gap is asserted in another test)
    if null == single.SIGN_NULL_NAME:
        assert all(len(surrogate[s]) == len(segment.frames[s]) for s in surrogate)


def three_cells() -> list[decl.C1mSingleCell]:
    return [cell("doi", 1, 80, "follow", 0), cell("doi", 7, 90, "fade", 0), cell("taker", 1, 80, "follow", 1)]


def market_for_calls(seed: int = 51) -> tuple[single.Segment, Scores]:
    panel = make_panel(520, seed=seed)
    signals = {
        ("doi", 1): noise(panel, seed + 1, 0.02),
        ("doi", 7): noise(panel, seed + 2, 0.02),
        ("taker", 1): noise(panel, seed + 3, 0.02),
    }
    return segment_of(panel, funding_frames(panel)), scores_of(signals)


def test_the_result_of_a_cell_does_not_depend_on_the_other_cells_of_the_call_or_their_order() -> None:
    segment, scores = market_for_calls()
    cells = three_cells()
    together = single.score_single_cells(segment, scores, cells, scores_panel=segment.panel, draws=FEW)
    reverse = single.score_single_cells(segment, scores, cells[::-1], scores_panel=segment.panel, draws=FEW)[::-1]
    alone = [single.score_single_cells(segment, scores, [c], scores_panel=segment.panel, draws=FEW)[0] for c in cells]

    for a, b, c in zip(together, reverse, alone, strict=True):
        for other in (b, c):
            assert other.line.line_id == a.line.line_id
            assert other.observed == a.observed
            assert other.p == a.p and other.p_sign == a.p_sign
            np.testing.assert_array_equal(other.null_draws, a.null_draws)
            np.testing.assert_array_equal(other.sign_draws, a.sign_draws)
    assert [r.line.line_id for r in together] == [decl.line_id(c) for c in cells]
    assert any(r.line.n_trades > 10 for r in together)
    assert len({tuple(r.null_draws) for r in together}) == len(together)  # distinct cells, distinct draws


def test_p_is_the_p_value_of_the_observed_figure_and_the_draws() -> None:
    segment, scores = market_for_calls(52)
    results = single.score_single_cells(segment, scores, three_cells(), scores_panel=segment.panel, draws=FEW)
    for r in results:
        assert len(r.null_draws) == FEW and len(r.sign_draws) == FEW
        # The p of r4.stats.p_value counted by hand: (1 + the draws at or above the observed figure) / (1 + draws).
        for p, draws in ((r.p, r.null_draws), (r.p_sign, r.sign_draws)):
            at_or_above = sum(1 for d in draws.tolist() if d >= r.observed)
            assert p == (1 + at_or_above) / (1 + FEW)
        assert r.p == p_value(r.observed, r.null_draws) and r.p_sign == p_value(r.observed, r.sign_draws)
        assert 1.0 / (FEW + 1) <= r.p <= 1.0
    # the draws are shared: two cells that hold the same positions (a cell and its delay arm differ, a cell and a
    # copy with another direction mirror) read the same bars, so the draws of different cells differ only through
    # their positions
    again = single.score_single_cells(segment, scores, three_cells(), scores_panel=segment.panel, draws=FEW)
    for a, b in zip(results, again, strict=True):
        np.testing.assert_array_equal(a.null_draws, b.null_draws)
        assert a.p == b.p


def test_observed_is_the_mean_net_log_return_per_bar_of_m1s_pooled_figure() -> None:
    segment, scores = market_for_calls(53)
    for r in single.score_single_cells(segment, scores, three_cells(), scores_panel=segment.panel, draws=2):
        returns = [bar_returns(r.line.trades[s], segment.frames[s], segment.costs[s]) for s in segment.symbols]
        assert r.observed == pytest.approx(pooled_per_bar(returns)["net"], rel=1e-12, abs=1e-18)
        assert r.line.n_trades > 0


def manual_figure(line: single.SingleLine, bars: dict[str, pd.DataFrame], costs: dict[str, float]) -> float:
    """The tested figure by plain loops from the line's trades: positions and fill costs fixed, returns from `bars`."""
    total, rows = 0.0, 0
    for symbol in line.symbols:
        trades = line.trades[symbol]
        n_real = len(line.positions[symbol])
        held = [0] * n_real
        fills = [0.0] * n_real
        for t in trades.itertuples():
            for k in range(t.entryIdx, t.exitIdx):
                held[k] += t.sign
            if t.markedOpen:
                held[n_real - 1] += t.sign
            fills[t.entryIdx] += costs[symbol]
            fills[t.exitIdx] += costs[symbol]
        frame = bars[symbol]
        n_s = len(frame)
        opens, closes = frame["open"].tolist(), frame["close"].tolist()
        for k in range(n_s):
            if k < n_s - 1:
                gross = held[k] * math.log(opens[k + 1] / opens[k])
            elif n_s == n_real:
                gross = held[k] * math.log(closes[k] / opens[k])
            else:
                gross = 0.0
            total += gross - fills[k]
        rows += n_s
    return total / rows


def test_the_figure_of_a_draw_keeps_the_real_positions_on_the_surrogate_bars_by_an_independent_loop() -> None:
    # Coin 1 and coin 6 have missing days, so a block shuffle skips blocks for them: their surrogates are shorter.
    panel = make_panel(
        520, seed=54, missing=tuple((d, 1) for d in range(100, 140, 7)) + tuple((d, 6) for d in range(300, 360, 11))
    )
    segment = segment_of(panel, funding_frames(panel))
    scores = scores_of({("doi", 1): noise(panel, 55, 0.02)})
    line = single.real_line(segment, scores, cell("doi", 1, 80, "follow"), scores_panel=panel)
    book_ = single.position_book([line])
    shorter = False
    for null in single.NULLS:
        for draw in range(4):
            bars = single.surrogate_frames(segment.frames, null, draw, SEED)
            shorter |= any(len(bars[s]) < len(segment.frames[s]) for s in bars)
            got = single.figures_on_bars(book_, bars)[0]
            assert got == pytest.approx(manual_figure(line, bars, segment.costs), rel=1e-10, abs=1e-15)
    assert shorter  # the block shuffle did skip blocks for the coins with gaps
    assert single.figures_on_bars(book_, segment.frames)[0] == pytest.approx(
        manual_figure(line, segment.frames, segment.costs), rel=1e-10, abs=1e-15
    )


def test_the_states_do_not_depend_on_the_order_of_price_returns_the_positions_are_never_recomputed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    segment, scores = market_for_calls(56)
    cells = three_cells()
    real_positions = {
        decl.line_id(c): {
            s: v.copy() for s, v in single.real_line(segment, scores, c, scores_panel=segment.panel).positions.items()
        }
        for c in cells
    }
    calls = {"states": 0}
    for name in ("single_states", "states_from_bands", "percentile_bands", "episodes_from_states"):
        original = getattr(single, name)

        def counted(*args: Any, _original: Any = original, **kwargs: Any) -> Any:
            calls["states"] += 1
            return _original(*args, **kwargs)

        monkeypatch.setattr(single, name, counted)

    seen: list[tuple[Any, int, dict[str, np.ndarray], np.ndarray]] = []

    def spy(positions: single.PositionBook, bars: Any) -> np.ndarray:
        snapshot = {s: positions.positions[s].copy() for s in positions.symbols}
        seen.append((positions, calls["states"], snapshot, bars["BTCUSDT"]["close"].to_numpy().copy()))
        return single.figures_on_bars(positions, bars)

    calls["states"] = 0
    single.score_single_cells(segment, scores, cells, scores_panel=segment.panel, draws=FEW, draw_fn=spy)
    after_real = seen[0][1]

    assert len(seen) == 1 + 2 * FEW  # the real bars, then FEW draws of each null
    assert all(item[0] is seen[0][0] for item in seen)  # one position book, handed to every draw
    assert all(item[1] == after_real for item in seen)  # no state or episode was computed after the real lines
    first = seen[0][2]
    for item in seen[1:]:
        for symbol in first:
            np.testing.assert_array_equal(item[2][symbol], first[symbol])
    assert len({item[3].tobytes() for item in seen}) == len(seen)  # the bars of every draw differ
    for i, c in enumerate(cells):
        for symbol in SYMBOLS:
            np.testing.assert_array_equal(first[symbol][i], real_positions[decl.line_id(c)][symbol])


def test_a_cell_with_no_trade_has_figure_zero_and_p_one_as_in_m1() -> None:
    panel = make_panel(450, seed=57)
    segment = segment_of(panel, funding_frames(panel))
    scores = scores_of({("fund", 1): np.full(panel.open.shape, np.nan)})
    (result,) = single.score_single_cells(segment, scores, [cell("fund", 1)], scores_panel=segment.panel, draws=FEW)
    line = result.line

    assert line.n_trades == 0 and line.open_at_end == 0
    assert result.observed == 0.0
    assert result.p == 1.0 and result.p_sign == 1.0  # M1: figure 0, every draw 0, so p = (1 + n) / (1 + n)
    assert not result.null_draws.any() and not result.sign_draws.any()
    assert line.mean_net_per_trade is None and line.funding_paid_per_trade is None
    assert line.net == 0.0 and not line.series.net.any()
    assert len(line.trades_frame) == 0
    assert list(line.trades_frame.columns) == list(single.TRADES_COLUMNS)
    assert str(line.trades_frame["sign"].dtype) == "int64" and str(line.trades_frame["covered"].dtype) == "bool"
    assert len(line.daily) == sum(len(f) for f in segment.frames.values())
    assert not line.daily[["gross", "cost", "net"]].to_numpy().any()


def test_unknown_funding_leaves_trades_uncovered_and_charges_nothing() -> None:
    segment, scores = market_for_calls(58)
    bare = single.prepare_segment(segment.panel, {}, segment.costs)
    line = single.real_line(bare, scores, cell("doi", 1), scores_panel=bare.panel)
    assert line.n_trades > 10
    assert line.covered == 0 and line.uncovered == line.n_trades
    assert line.funding == 0.0 and line.funding_paid_per_trade is None
    assert line.trades_frame["fundingPaid"].isna().all() and not line.trades_frame["covered"].any()


# 5. The delay arm, the baseline, a gap, the call


def test_the_delay_arm_fills_one_bar_later_on_the_same_bars() -> None:
    segment, scores = market_for_calls(59)
    now, later = (
        single.real_line(segment, scores, cell("doi", 1, 80, "follow", d), scores_panel=segment.panel) for d in (0, 1)
    )
    assert now.n_trades > 10
    for symbol in SYMBOLS:
        a, b = now.trades[symbol], later.trades[symbol]
        # The same signals, so the same trades one row later: entry known + 2 against known + 1.
        shared = b[b["signalIdx"].isin(a["signalIdx"])]
        both = a[a["signalIdx"].isin(shared["signalIdx"])]
        assert len(shared) > 0
        np.testing.assert_array_equal(shared["entryIdx"].to_numpy(), both["entryIdx"].to_numpy() + 1)
        complete = ~both["markedOpen"].to_numpy() & ~shared["markedOpen"].to_numpy()
        np.testing.assert_array_equal(shared["exitIdx"].to_numpy()[complete], both["exitIdx"].to_numpy()[complete] + 1)
    # The two arms hold the same days and bars: every coin, every bar, a flat bar as zero.
    keys = ["symbol", "day", "bars"]
    pd.testing.assert_frame_equal(now.daily[keys], later.daily[keys])
    np.testing.assert_array_equal(now.series.days, later.series.days)
    assert now.line_id.endswith("-d0") and later.line_id.endswith("-d1")


def test_the_baseline_holds_the_sign_of_the_expanding_mean_return() -> None:
    panel = make_panel(300, seed=60, missing=((120, 3),))
    segment = segment_of(panel, funding_frames(panel))
    line = single.baseline_line(segment)

    assert line.line_id == decl.SINGLE_BASELINE_ID == "c1m1-baseline"
    for symbol in segment.symbols:
        frame = segment.frames[symbol]
        closes = frame["close"].tolist()
        returns = [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]
        positions = line.positions[symbol]
        for k in range(2, len(frame) - 1):
            mean = sum(returns[: k - 1]) / (k - 1)  # returns of bars 1 to k - 1: known at the close of bar k - 1
            assert positions[k] == (1 if mean > 0.0 else -1)
        assert positions[0] == 0 and positions[1] == 0
    direct, _ = rule_trades(
        baseline_episodes(segment.frames["ADAUSDT"]), segment.frames["ADAUSDT"], DAY_MS, delay=0, mark_open_at_end=True
    )
    pd.testing.assert_frame_equal(line.trades["ADAUSDT"], direct)
    assert line.open_at_end == len(segment.symbols)  # each coin's last run is open at the end


def test_a_missing_day_splits_a_run_into_two_trades_on_the_coins_own_rows() -> None:
    panel = make_panel(12, seed=61, missing=((5, 0),))
    segment = segment_of(panel)
    states = np.zeros((12, 10), dtype=np.int8)
    states[3:9, 0] = 1
    line = single.line_from_states(segment, "gap", states, 0)
    trades = line.trades["ADAUSDT"]
    # The coin's rows skip day 5: days 3, 4 are rows 3, 4 and days 6, 7, 8 are rows 5, 6, 7.
    # The first run (days 3, 4) has its exit signal on day 5, which has no bar: endIdx is the row of its last day (4),
    # so it leaves at row 5, the first bar that exists. The second run (days 6, 7, 8 = rows 5, 6, 7) has its exit signal
    # on day 9 (row 8) and leaves at row 9.
    assert trades["signalIdx"].tolist() == [3, 5]
    assert trades["exitSignalIdx"].tolist() == [4, 8]
    assert trades["entryIdx"].tolist() == [4, 6]
    assert trades["exitIdx"].tolist() == [5, 9]
    assert not trades["markedOpen"].any()
    assert len(segment.frames["ADAUSDT"]) == 11


def test_a_funding_frame_with_a_row_in_the_sealed_span_is_refused() -> None:
    panel = make_panel(30, seed=64)
    last_allowed = pd.DataFrame(
        {
            "time": [EXPLORE_END_MS - 8 * HOUR_MS, EXPLORE_END_MS - HOUR_MS // 2 - 1],
            "rate": [1e-4, 1e-4],
            "intervalHours": [8.0, 8.0],
        }
    )
    segment = single.prepare_segment(panel, {"BTCUSDT": last_allowed}, costs_of(panel))
    assert len(segment.funding["BTCUSDT"]) == 2
    # a stamp in the last half hour rounds onto the boundary and is refused (the hourly rounding of the charge)
    for stamp in (EXPLORE_END_MS - HOUR_MS // 2, EXPLORE_END_MS - 1):
        rounding = last_allowed.assign(time=[EXPLORE_END_MS - 8 * HOUR_MS, stamp])
        with pytest.raises(ValueError, match="sealed span"):
            single.prepare_segment(panel, {"BTCUSDT": rounding}, costs_of(panel))
    at_the_end = pd.DataFrame(
        {"time": [EXPLORE_END_MS - 8 * HOUR_MS, EXPLORE_END_MS], "rate": [1e-4, 1e-4], "intervalHours": [8.0, 8.0]}
    )
    with pytest.raises(ValueError, match="sealed span"):
        single.prepare_segment(panel, {"BTCUSDT": at_the_end}, costs_of(panel))
    later = at_the_end.assign(time=[EXPLORE_END_MS + DAY_MS, EXPLORE_END_MS + 2 * DAY_MS])
    with pytest.raises(ValueError, match="BTCUSDT"):
        single.prepare_segment(panel, {"ETHUSDT": last_allowed, "BTCUSDT": later}, costs_of(panel))
    # an unknown (None) funding frame is still allowed
    assert single.prepare_segment(panel, {"BTCUSDT": None}, costs_of(panel)).funding["BTCUSDT"] is None


def with_panel(panel: book.Panel, **changes: Any) -> book.Panel:
    fields = {name: getattr(panel, name) for name in ("days", "symbols", "open", "high", "low", "close", "volume")}
    fields["quote_volume"] = panel.quote_volume
    fields.update(changes)
    return book.Panel(**fields)


def test_the_scores_must_belong_to_the_panel_in_every_entry_point() -> None:
    panel = make_panel(400, seed=65)
    signal = noise(panel, 66)
    scores = scores_of({("doi", 1): signal})
    segment = segment_of(panel)
    c = cell("doi", 1)

    # The same panel (also an equal copy) passes everywhere.
    single.single_states(scores, panel, c, scores_panel=panel)
    single.real_line(segment, scores, c, scores_panel=with_panel(panel))
    single.score_single_cells(segment, scores, [c], scores_panel=panel, draws=2)

    shifted = with_panel(panel, days=panel.days + DAY_MS)
    renamed = with_panel(panel, symbols=(*panel.symbols[:-1], "ZZZUSDT"))
    fewer = book.Panel(
        days=panel.days,
        symbols=panel.symbols[:9],
        open=panel.open[:, :9].copy(),
        high=panel.high[:, :9].copy(),
        low=panel.low[:, :9].copy(),
        close=panel.close[:, :9].copy(),
        volume=panel.volume[:, :9].copy(),
        quote_volume=panel.quote_volume[:, :9].copy(),
    )
    shorter = make_panel(399, seed=65)
    cases = [(shifted, "days differ.*row 0 is"), (renamed, "symbols differ.*column 9 is 'ZZZUSDT'")]
    cases += [(fewer, "9 symbols against 10"), (shorter, "399 days against 400")]
    for other, message in cases:
        with pytest.raises(ValueError, match=message):
            single.single_states(scores, panel, c, scores_panel=other)
        with pytest.raises(ValueError, match=message):
            single.real_line(segment, scores, c, scores_panel=other)
        with pytest.raises(ValueError, match=message):
            single.score_single_cells(segment, scores, [c], scores_panel=other, draws=2)
    # a score matrix built on another start day with the same shape is exactly what the shape check alone let through
    one_day_later = with_panel(panel, days=panel.days + DAY_MS)
    with pytest.raises(ValueError, match="another panel"):
        single.single_states(scores, one_day_later, c, scores_panel=panel)


def test_causality_regression_a_signal_of_the_days_own_return_earns_nothing_at_delay_0() -> None:
    """On iid returns with open(t + 1) = close(t) and no cost, a signal that is the day's OWN log return is known only
    at the end of the day, so a rule that trades it from the next open cannot earn. The old exit timing (leaving at the
    open of the day after the LAST day in state) held a position over day d only when the state of day d was still on,
    which uses the return of day d itself: it earned about 28 bps a bar on such data."""
    n_days, n_coins = 1500, 10
    rng = np.random.default_rng(20261204)
    log_ret = rng.standard_normal((n_days, n_coins)) * 0.02
    close = 100.0 * np.exp(np.cumsum(log_ret, axis=0))
    opens = np.vstack([np.full((1, n_coins), 100.0), close[:-1]])  # open(t + 1) = close(t)
    volume = np.ones((n_days, n_coins))
    panel = book.Panel(
        days=(synth.PANEL_START_DAY + np.arange(n_days, dtype=np.int64)) * book.DAY_MS,
        symbols=SYMBOLS,
        open=opens,
        high=np.maximum(opens, close) * 1.001,
        low=np.minimum(opens, close) * 0.999,
        close=close,
        volume=volume,
        quote_volume=volume * close,
    )
    scores = scores_of({("oipx", 1): np.log(close / opens)})  # the day's own return, known at the end of day t
    segment = single.prepare_segment(panel, {}, {symbol: 0.0 for symbol in SYMBOLS})
    c = cell("oipx", 1, 80, "follow", 0)
    states = single.single_states(scores, panel, c, scores_panel=panel)
    line = single.real_line(segment, scores, c, scores_panel=panel)

    # The return of each row from its open to the next open (the last row from its open to its close).
    r = np.vstack([np.log(opens[1:] / opens[:-1]), np.log(close[-1:] / opens[-1:])])
    held = np.column_stack([line.positions[s] for s in SYMBOLS])

    def mean_and_se(position: np.ndarray) -> tuple[float, float]:
        x = position * r
        return float(x.mean()), float(x.std(ddof=1) / math.sqrt(x.size))

    figure = single.figures_on_bars(single.position_book([line]), segment.frames)[0]
    mean, se = mean_and_se(held)
    assert figure == pytest.approx(mean, rel=1e-9, abs=1e-15)
    assert np.abs(held).sum() > 2000  # the rule trades, the test is not on an empty book
    assert line.n_trades > 500
    assert abs(figure) < 3.0 * se  # no edge: the delay-0 figure is within 3 standard errors of zero
    # The position over day d is the state of day d - 1, a function of data up to the open of day d.
    np.testing.assert_array_equal(held[1:-1], states[:-2].astype(np.float64))

    # The old timing, built by hand: held over day d only when the state of day d is still the run's sign.
    old = np.zeros_like(held)
    old[1:] = np.where(states[:-1] == states[1:], states[:-1], 0)
    old_mean, old_se = mean_and_se(old)
    assert old_mean > 10.0 * old_se  # the regression bites: the look-ahead timing is far from zero on the same data
    assert old_mean > 0.001
    assert old_mean > 10.0 * abs(figure)


def test_a_state_matrix_of_the_wrong_shape_a_repeated_cell_and_bad_draws_are_refused() -> None:
    segment, scores = market_for_calls(62)
    with pytest.raises(ValueError, match="panel's shape"):
        single.line_from_states(segment, "x", np.zeros((3, 3), dtype=np.int8), 0)
    with pytest.raises(ValueError, match="twice"):
        single.score_single_cells(
            segment, scores, [cell("doi", 1), cell("doi", 1)], scores_panel=segment.panel, draws=2
        )
    for bad in (0, -1, True, 2.0):
        with pytest.raises(ValueError, match="draws"):
            single.score_single_cells(segment, scores, [cell("doi", 1)], scores_panel=segment.panel, draws=bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="cells"):
        single.score_single_cells(segment, scores, [], scores_panel=segment.panel, draws=2)


def test_a_cost_is_taken_from_m1s_form_when_none_is_given() -> None:
    panel = make_panel(40, seed=63)
    segment = single.prepare_segment(panel, {})
    assert segment.costs == {s: m1._cost(s) for s in SYMBOLS}
    assert segment.costs["BTCUSDT"] == pytest.approx(0.0005 + 1 / 10_000)
    with pytest.raises(ValueError, match="no cost"):
        single.prepare_segment(panel, {}, {"BTCUSDT": 0.001})
