"""Tests for sandbox.c1m_features: the metrics rows to daily values, the funding sums, the pairs file and the scores.

Synthetic and hand-made data only: no file under `data/`, no pull, no network, and no file dated 2025-01-01 or later.
The direct computations below are written as plain loops over rows, settlements and days, independent of the
vectorised code under test.
"""

from __future__ import annotations

import ast
import dataclasses
import math
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sandbox import EXPLORE_END_MS, book
from sandbox import c1m_declaration as decl
from sandbox import c1m_features as feat
from sandbox.checks.c1m_coverage import LOCKED_METRICS_FILES

DAY = 86_400_000
HOUR = 3_600_000
FIVE = 300_000
D0 = int(datetime(2023, 1, 1, tzinfo=UTC).timestamp()) * 1000
SOURCE = Path(feat.__file__)
LN2 = math.log(2)
NAN = math.nan


# Helpers


def make_panel(symbols: tuple[str, ...], n_days: int, *, seed: int = 0, absent: np.ndarray | None = None) -> book.Panel:
    """Daily bars: a random walk per coin, the open of a day is the close of the day before. `absent` blanks a bar."""
    rng = np.random.default_rng(seed)
    n = len(symbols)
    ret = rng.normal(0.0, 0.02, (n_days, n))
    close = 100.0 * np.exp(np.cumsum(ret, axis=0))
    open_ = np.vstack([np.full((1, n), 100.0), close[:-1]])
    high = np.maximum(open_, close) * 1.01
    low = np.minimum(open_, close) * 0.99
    volume = np.full((n_days, n), 1000.0)
    quote = volume * close
    arrays = {"open": open_, "high": high, "low": low, "close": close, "volume": volume, "quote_volume": quote}
    if absent is not None:
        for name in arrays:
            arrays[name] = np.where(absent, np.nan, arrays[name])
    return book.Panel(days=D0 + np.arange(n_days, dtype=np.int64) * DAY, symbols=symbols, **arrays)


def replace_panel(panel: book.Panel, **fields: np.ndarray) -> book.Panel:
    return dataclasses.replace(panel, **fields)


def regular_times(start: int, end: int) -> np.ndarray:
    return np.arange(start, end + 1, FIVE, dtype=np.int64)


def metrics_frame(times: np.ndarray, **columns: np.ndarray | float) -> pd.DataFrame:
    n = len(times)
    data: dict[str, object] = {"time": times}
    for name in ("openInterest", "openInterestValue", "topTraderAccountRatio", *feat.RATIO_COLUMNS):
        value = columns.get(name, 1.0)
        data[name] = np.full(n, value, dtype=np.float64) if np.isscalar(value) else np.asarray(value, dtype=np.float64)
    return pd.DataFrame(data)


def cutoff(day_index: int, base: int = D0) -> int:
    """T(j) for the panel whose first day is `base`."""
    return base + (day_index + 1) * DAY - HOUR


# Layer 1: rows to daily values


def three_day_frame() -> tuple[pd.DataFrame, np.ndarray]:
    """Rows every 5 minutes from T(0) - 1 day to T(2), with boundary and invalid rows planted."""
    panel_days = D0 + np.arange(3, dtype=np.int64) * DAY
    times = regular_times(cutoff(0) - DAY, cutoff(2))
    oi = 1000.0 + (times - D0) / FIVE
    top = np.full(len(times), 2.0)
    glob = np.full(len(times), 3.0)
    taker = np.full(len(times), 0.5)
    top[times == cutoff(0) - DAY] = 1e6  # exactly one day before T(0): not in the window of day 0
    top[times == cutoff(1)] = math.exp(5.0)  # exactly T(1): in the window of day 1, not in day 2's
    in_window_1 = np.flatnonzero((times > cutoff(1) - DAY) & (times <= cutoff(1)))
    for position, bad in zip(in_window_1[10:14], (0.0, -1.0, np.nan, np.inf), strict=True):
        taker[position] = bad
    frame = metrics_frame(
        times, openInterest=oi, topTraderPositionRatio=top, globalAccountRatio=glob, takerLongShortRatio=taker
    )
    return frame, panel_days


def test_layer_one_windows_boundaries_and_invalid_ratios() -> None:
    frame, panel_days = three_day_frame()
    off_grid = pd.DataFrame(
        {c: [1e9] for c in frame.columns} | {"time": [D0 + 7 * 60_000]},
    )
    coin, counts = feat.coin_daily_metrics(pd.concat([frame, off_grid], ignore_index=True), panel_days)
    top, glob, taker = (feat.RATIO_COLUMNS[k] for k in range(3))
    assert counts == {"rows": len(frame) + 1, "offGridRows": 1, "lockedDays": 0}
    np.testing.assert_array_equal(coin.lncount[top], [288, 288, 288])
    np.testing.assert_allclose(coin.lnsum[top], [288 * LN2, 287 * LN2 + 5.0, 288 * LN2], rtol=1e-12)
    np.testing.assert_array_equal(coin.lncount[glob], [288, 288, 288])
    np.testing.assert_allclose(coin.lnsum[glob], [288 * math.log(3.0)] * 3, rtol=1e-12)
    # zero, negative, NaN and infinite ratios are not counted, in day 1's window only
    np.testing.assert_array_equal(coin.lncount[taker], [288, 284, 288])
    np.testing.assert_allclose(
        coin.lnsum[taker], [288 * math.log(0.5), 284 * math.log(0.5), 288 * math.log(0.5)], rtol=1e-12
    )
    # the open interest is the row at T(j)
    np.testing.assert_allclose(coin.oi, [1000.0 + (cutoff(j) - D0) / FIVE for j in range(3)])


def test_layer_one_open_interest_age_limit_is_one_hour() -> None:
    frame, panel_days = three_day_frame()
    t1 = cutoff(1)
    # no row in (T - 1 hour, T]: the last row is exactly 1 hour old and is still used
    kept = frame[~((frame["time"] > t1 - HOUR) & (frame["time"] <= t1))]
    coin, _ = feat.coin_daily_metrics(kept, panel_days)
    assert coin.oi[1] == pytest.approx(1000.0 + (t1 - HOUR - D0) / FIVE)
    # one more row removed: 1 hour and 5 minutes old, so there is none
    older = kept[kept["time"] != t1 - HOUR]
    coin, _ = feat.coin_daily_metrics(older, panel_days)
    assert math.isnan(coin.oi[1])
    assert not math.isnan(coin.oi[0]) and not math.isnan(coin.oi[2])
    # the last row at or before T is the row used even when its own value is empty
    blank = frame.copy()
    blank.loc[blank["time"] == t1, "openInterest"] = np.nan
    coin, _ = feat.coin_daily_metrics(blank, panel_days)
    assert math.isnan(coin.oi[1])
    # a row after T is never used
    only_after = frame[frame["time"] > t1]
    coin, _ = feat.coin_daily_metrics(only_after, panel_days)
    assert math.isnan(coin.oi[1])


def test_layer_one_refuses_a_row_of_2025_and_duplicates_and_sorts() -> None:
    panel_days = D0 + np.arange(3, dtype=np.int64) * DAY
    late = metrics_frame(np.array([EXPLORE_END_MS], dtype=np.int64))
    with pytest.raises(ValueError, match="2025-01-01"):
        feat.coin_daily_metrics(late, panel_days)
    last_allowed = metrics_frame(np.array([EXPLORE_END_MS - FIVE], dtype=np.int64))
    feat.coin_daily_metrics(last_allowed, panel_days)
    frame, panel_days = three_day_frame()
    shuffled = frame.sample(frac=1.0, random_state=4).reset_index(drop=True)
    a, _ = feat.coin_daily_metrics(frame, panel_days)
    b, _ = feat.coin_daily_metrics(shuffled, panel_days)
    np.testing.assert_array_equal(a.oi, b.oi)
    for column in feat.RATIO_COLUMNS:
        np.testing.assert_array_equal(a.lncount[column], b.lncount[column])
        np.testing.assert_allclose(a.lnsum[column], b.lnsum[column], rtol=1e-12)
    with pytest.raises(ValueError, match="duplicate"):
        feat.coin_daily_metrics(pd.concat([frame, frame.iloc[:1]], ignore_index=True), panel_days)
    with pytest.raises(ValueError, match="column"):
        feat.coin_daily_metrics(frame.drop(columns=["globalAccountRatio"]), panel_days)


def test_layer_one_empty_frame_has_no_values() -> None:
    panel_days = D0 + np.arange(3, dtype=np.int64) * DAY
    coin, counts = feat.coin_daily_metrics(metrics_frame(np.empty(0, dtype=np.int64)), panel_days)
    assert counts == {"rows": 0, "offGridRows": 0, "lockedDays": 0}
    assert np.isnan(coin.oi).all()
    for column in feat.RATIO_COLUMNS:
        assert (coin.lncount[column] == 0).all() and (coin.lnsum[column] == 0.0).all()


def test_the_locked_file_list_marks_the_named_days_missing() -> None:
    assert LOCKED_METRICS_FILES == (("AERGOUSDT", "2024-12-31"), ("LITUSDT", "2024-12-31"), ("SXPUSDT", "2024-12-31"))
    start = int(datetime(2024, 12, 29, tzinfo=UTC).timestamp()) * 1000
    panel_days = start + np.arange(3, dtype=np.int64) * DAY
    symbols = ("AERGOUSDT", "BTCUSDT")
    times = regular_times(start - HOUR, start + 3 * DAY - FIVE)  # no row of 2025-01-01
    frames = {s: metrics_frame(times, topTraderPositionRatio=2.0, openInterest=5.0) for s in symbols}
    mask = feat.locked_metrics_days(LOCKED_METRICS_FILES, symbols, panel_days)
    assert mask.tolist() == [[False, False], [False, False], [True, False]]
    daily, counts = feat.daily_metrics(frames, symbols, panel_days)
    assert daily.missing.tolist() == mask.tolist()
    top = feat.RATIO_COLUMNS[0]
    # the rows exist in the frame, but the named day has no values for AERGOUSDT and still has them for BTCUSDT
    assert math.isnan(daily.oi[2, 0]) and daily.oi[2, 1] == 5.0
    assert daily.lncount[top][:, 0].tolist() == [288, 288, 0]
    assert daily.lncount[top][:, 1].tolist() == [288, 288, 288]
    assert daily.lnsum[top][2, 0] == 0.0
    assert counts["AERGOUSDT"]["lockedDays"] == 1 and counts["BTCUSDT"]["lockedDays"] == 0
    # the list is a parameter: another named pair marks another day, a pair off the panel marks nothing
    other = feat.locked_metrics_days(
        [("BTCUSDT", "2024-12-30"), ("BTCUSDT", "2020-01-01"), ("XYZ", "2024-12-31")], symbols, panel_days
    )
    assert other.tolist() == [[False, False], [False, True], [False, False]]
    with pytest.raises(ValueError, match="not a day"):
        feat.locked_metrics_days([("BTCUSDT", "2024-12")], symbols, panel_days)


def test_daily_metrics_stacks_coins_and_gives_a_missing_coin_no_values() -> None:
    frame, panel_days = three_day_frame()
    daily, counts = feat.daily_metrics({"BBBUSDT": frame}, ("AAAUSDT", "BBBUSDT"), panel_days)
    assert daily.symbols == ("AAAUSDT", "BBBUSDT")
    assert np.isnan(daily.oi[:, 0]).all() and not np.isnan(daily.oi[:, 1]).any()
    assert counts["AAAUSDT"]["rows"] == 0 and counts["BBBUSDT"]["rows"] == len(frame)
    assert (daily.lncount[feat.RATIO_COLUMNS[0]][:, 0] == 0).all()


# Layer 2: daily values to scores, against direct loops


def make_inputs(seed: int = 3, n_days: int = 40) -> feat.DailyInputs:
    rng = np.random.default_rng(seed)
    symbols = ("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT")
    n = len(symbols)
    absent = np.zeros((n_days, n), dtype=bool)
    absent[:5, 3] = True
    absent[[11, 12], 2] = True
    absent[20, 0] = True
    panel = make_panel(symbols, n_days, seed=seed, absent=absent)
    multiplier = np.array([1.0, 1000.0, 1.0, np.nan])
    b = rng.normal(0.0, 0.02, (n_days, n))
    b[30, 0] = LN2 + 1e-6
    b[31, 0] = LN2 - 1e-3
    with np.errstate(invalid="ignore"):
        spot = panel.close / (np.where(np.isfinite(multiplier), multiplier, 1.0)[None, :] * np.exp(b))
    spot = np.where(rng.random((n_days, n)) < 0.01, np.nan, spot)
    spot[30, 0] = panel.close[30, 0] / np.exp(LN2 + 1e-6)
    spot[31, 0] = panel.close[31, 0] / np.exp(LN2 - 1e-3)
    oi = np.exp(10.0 + np.cumsum(rng.normal(0.0, 0.05, (n_days, n)), axis=0))
    oi = np.where(rng.random((n_days, n)) < 0.02, np.nan, oi)
    oi[3, 1] = 0.0
    oi[4, 1] = -5.0
    lncount = {}
    lnsum = {}
    for column in feat.RATIO_COLUMNS:
        counts = np.full((n_days, n), 288, dtype=np.int64)
        low = rng.random((n_days, n)) < 0.2
        counts[low] = rng.integers(150, 289, int(low.sum()))
        counts[rng.random((n_days, n)) < 0.05] = 0
        lncount[column] = counts
        lnsum[column] = rng.normal(0.0, 30.0, (n_days, n))
    funding_ok = rng.random((n_days, n)) > 0.02
    funding_ok[9, 1] = False
    funding_ok[16, 0] = False
    return feat.DailyInputs(
        panel=panel,
        spot_close=spot,
        multiplier=multiplier,
        oi=oi,
        lnsum=lnsum,
        lncount=lncount,
        funding_sum=rng.normal(0.0, 3e-4, (n_days, n)),
        funding_ok=funding_ok,
    )


def d_first_bar(inp: feat.DailyInputs, i: int) -> int:
    """The first day on which coin i has a bar, or the number of days if it has none (a loop, no vector tricks)."""
    for j in range(inp.panel.open.shape[0]):
        if math.isfinite(float(inp.panel.open[j, i])):
            return j
    return inp.panel.open.shape[0]


def d_fund(inp: feat.DailyInputs, t: int, i: int, length: int) -> float:
    if t - length + 1 < 0 or not np.isfinite(inp.panel.open[t, i]):
        return NAN
    if t - length + 1 < d_first_bar(inp, i):  # the window reaches back before the coin's first bar
        return NAN
    total = 0.0
    for j in range(t - length + 1, t + 1):
        if not inp.funding_ok[j, i]:
            return NAN
        total += float(inp.funding_sum[j, i])
    return total / length


def d_b(inp: feat.DailyInputs, j: int, i: int) -> float:
    c, s, m = float(inp.panel.close[j, i]), float(inp.spot_close[j, i]), float(inp.multiplier[i])
    if not (math.isfinite(c) and math.isfinite(s) and math.isfinite(m)) or s <= 0.0:
        return NAN
    b = math.log(c / (m * s))
    return NAN if abs(b) > LN2 else b


def d_basis(inp: feat.DailyInputs, t: int, i: int, length: int) -> float:
    if t - length + 1 < 0:
        return NAN
    values = [d_b(inp, j, i) for j in range(t - length + 1, t + 1)]
    return NAN if any(math.isnan(v) for v in values) else sum(values) / length


def d_oi(inp: feat.DailyInputs, j: int, i: int) -> float:
    v = float(inp.oi[j, i])
    return v if math.isfinite(v) and v > 0.0 else NAN


def d_doi(inp: feat.DailyInputs, t: int, i: int, length: int) -> float:
    if t - length < 0:
        return NAN
    a, b = d_oi(inp, t, i), d_oi(inp, t - length, i)
    return NAN if math.isnan(a) or math.isnan(b) else math.log(a / b)


def d_ret_sign(inp: feat.DailyInputs, t: int, i: int, length: int) -> float:
    if t - length + 1 < 0:
        return NAN
    total = 0.0
    for j in range(t - length + 1, t + 1):
        o, c = float(inp.panel.open[j, i]), float(inp.panel.close[j, i])
        if math.isnan(o) or math.isnan(c):
            return NAN
        total += math.log(c / o)
    return float((total > 0.0) - (total < 0.0))


def d_ratio(inp: feat.DailyInputs, column: str, t: int, i: int, length: int) -> float:
    if t - length + 1 < 0:
        return NAN
    count = sum(int(inp.lncount[column][j, i]) for j in range(t - length + 1, t + 1))
    if count * 5 < 4 * 288 * length:
        return NAN
    return sum(float(inp.lnsum[column][j, i]) for j in range(t - length + 1, t + 1)) / count


def direct_value(inp: feat.DailyInputs, name: str, t: int, i: int, length: int) -> float:
    if name == "fund":
        return d_fund(inp, t, i, length)
    if name == "fdelta":
        a, b = d_fund(inp, t, i, length), d_fund(inp, t - length, i, length) if t - length >= 0 else NAN
        return NAN if math.isnan(a) or math.isnan(b) else a - b
    if name == "basis":
        return d_basis(inp, t, i, length)
    if name == "bchg":
        a, b = d_basis(inp, t, i, length), d_basis(inp, t - length, i, length) if t - length >= 0 else NAN
        return NAN if math.isnan(a) or math.isnan(b) else a - b
    if name == "doi":
        return d_doi(inp, t, i, length)
    if name == "oipx":
        a, s = d_doi(inp, t, i, length), d_ret_sign(inp, t, i, length)
        return NAN if math.isnan(a) or math.isnan(s) else a * s
    return d_ratio(inp, feat.RATIO_SIGNALS[name], t, i, length)


@pytest.mark.parametrize("n_days", [40, 100])
def test_every_score_equals_a_direct_loop(n_days: int) -> None:
    inp = make_inputs(n_days=n_days)
    scores = feat.scores_from_daily(inp)
    assert sorted(scores.matrices) == sorted((n, length) for n in feat.SIGNAL_NAMES for length in (1, 7, 30))
    t_len, n = inp.panel.open.shape
    for (name, length), matrix in scores.matrices.items():
        assert matrix.shape == (t_len, n) and matrix.dtype == np.float64
        direct = np.array([[direct_value(inp, name, t, i, length) for i in range(n)] for t in range(t_len)])
        np.testing.assert_allclose(matrix, direct, rtol=1e-12, atol=1e-13, equal_nan=True, err_msg=f"{name} L{length}")
        if n_days == 40 and name in ("fdelta", "bchg") and length == 30:
            assert np.isnan(matrix).all()  # needs 59 days of history
        else:
            assert np.isfinite(matrix).sum() > (20 if length < 30 else 3), f"{name} L{length} tests too little"


def test_names_and_lookbacks_can_be_limited() -> None:
    inp = make_inputs()
    full = feat.scores_from_daily(inp)
    part = feat.scores_from_daily(inp, lookbacks=(7,), names=("fdelta", "oipx"))
    assert sorted(part.matrices) == [("fdelta", 7), ("oipx", 7)]
    np.testing.assert_array_equal(part.matrices[("fdelta", 7)], full.matrices[("fdelta", 7)])
    with pytest.raises(ValueError, match="unknown"):
        feat.scores_from_daily(inp, names=("nope",))
    with pytest.raises(ValueError, match="lookback"):
        feat.scores_from_daily(inp, lookbacks=(0,))


def test_the_funding_level_and_the_change() -> None:
    inp = make_inputs()
    scores = feat.scores_from_daily(inp)
    fund7 = feat.signal_matrix(scores, "fund", 7)
    fdelta7 = feat.signal_matrix(scores, "fdelta", 7)
    both = np.isfinite(fund7[14:]) & np.isfinite(fund7[7:-7])
    assert both.any()
    np.testing.assert_allclose(fdelta7[14:][both], (fund7[14:] - fund7[7:-7])[both])
    # NaN when either level is missing
    assert np.isnan(fdelta7[14:][~both]).all()
    assert np.isnan(fdelta7[:7]).all()
    # a coin with no perp bar on day t has no level (coin CCC, days 11 and 12)
    assert np.isnan(fund7[[11, 12], 2]).all()


def test_basis_bound_multiplier_and_unpaired_perp() -> None:
    inp = make_inputs()
    scores = feat.scores_from_daily(inp)
    # AAAUSDT day 30 sits just above ln 2 (no basis), day 31 just below (a basis)
    b = np.log(inp.panel.close[[30, 31], 0] / inp.spot_close[[30, 31], 0])
    assert abs(b[0]) > LN2 and abs(b[1]) < LN2
    np.testing.assert_array_equal(scores.basis_bound_days, [1, 0, 0, 0])
    for length in (1, 7, 30):
        basis = feat.signal_matrix(scores, "basis", length)
        assert np.isnan(basis[30 : 30 + length, 0]).all()
    assert not np.isnan(feat.signal_matrix(scores, "basis", 1)[31, 0])
    # a perp without a pair has no basis at all
    for length in (1, 7, 30):
        assert np.isnan(feat.signal_matrix(scores, "basis", length)[:, 3]).all()
        assert np.isnan(feat.signal_matrix(scores, "bchg", length)[:, 3]).all()


def test_a_basis_exactly_at_the_bound_is_kept_and_a_thousand_multiplier_matches() -> None:
    n_days = 12
    symbols = ("AAAUSDT", "BBBUSDT")
    base = make_panel(("AAAUSDT",), n_days, seed=2)
    scaled = {
        k: np.concatenate(
            [getattr(base, k), getattr(base, k) * (1000.0 if k not in ("volume", "quote_volume") else 1.0)], axis=1
        )
        for k in ("open", "high", "low", "close", "volume", "quote_volume")
    }
    panel = book.Panel(days=base.days, symbols=symbols, **scaled)
    multiplier = np.array([1.0, 1000.0])
    rng = np.random.default_rng(1)
    spot = base.close[:, 0] / np.exp(rng.normal(0.0, 0.02, n_days))
    # the same spot, a perp priced 1000 times higher and m = 1000: the same basis
    same = feat.scores_from_daily(
        dummy_inputs(panel, spot_close=np.column_stack([spot, spot]), multiplier=multiplier),
        lookbacks=(1, 3),
        names=("basis", "bchg"),
    )
    for key, matrix in same.matrices.items():
        np.testing.assert_allclose(matrix[:, 0], matrix[:, 1], rtol=1e-9, atol=1e-13, equal_nan=True, err_msg=str(key))
    assert np.isfinite(same.matrices[("basis", 3)]).sum() == 2 * (n_days - 2)
    # b = ln 2 exactly on day 5 (the perp is twice the spot): |b| is not above the bound, the day is kept
    exact = spot.copy()
    exact[5] = base.close[5, 0] / 2.0
    out = feat.scores_from_daily(
        dummy_inputs(panel, spot_close=np.column_stack([exact, spot]), multiplier=multiplier),
        lookbacks=(1, 3),
        names=("basis", "bchg"),
    )
    assert out.matrices[("basis", 1)][5, 0] == pytest.approx(LN2, rel=1e-12)
    assert out.basis_bound_days.tolist() == [0, 0]
    # a hair above ln 2 removes the day and every window that contains it
    over = spot.copy()
    over[5] = base.close[5, 0] / (2.0 * (1.0 + 1e-6))
    out = feat.scores_from_daily(
        dummy_inputs(panel, spot_close=np.column_stack([over, spot]), multiplier=multiplier),
        lookbacks=(1, 3),
        names=("basis", "bchg"),
    )
    assert out.basis_bound_days.tolist() == [1, 0]
    assert math.isnan(out.matrices[("basis", 1)][5, 0]) and not math.isnan(out.matrices[("basis", 1)][5, 1])
    assert np.isnan(out.matrices[("basis", 3)][5:8, 0]).all() and not np.isnan(out.matrices[("basis", 3)][8, 0])
    # bchg of day 8 reads the windows 6 to 8 and 3 to 5, and day 5 is inside the second one
    assert math.isnan(out.matrices[("bchg", 3)][8, 0]) and not math.isnan(out.matrices[("bchg", 3)][8, 1])


def dummy_inputs(
    panel: book.Panel,
    *,
    spot_close: np.ndarray | None = None,
    multiplier: np.ndarray | None = None,
    oi: np.ndarray | None = None,
    lncount: dict[str, np.ndarray] | None = None,
    lnsum: dict[str, np.ndarray] | None = None,
    funding_sum: np.ndarray | None = None,
    funding_ok: np.ndarray | None = None,
) -> feat.DailyInputs:
    t_len, n = panel.open.shape
    return feat.DailyInputs(
        panel=panel,
        spot_close=np.full((t_len, n), np.nan) if spot_close is None else spot_close,
        multiplier=np.full(n, np.nan) if multiplier is None else multiplier,
        oi=np.full((t_len, n), np.nan) if oi is None else oi,
        lnsum=lnsum or {c: np.zeros((t_len, n)) for c in feat.RATIO_COLUMNS},
        lncount=lncount or {c: np.full((t_len, n), 288, dtype=np.int64) for c in feat.RATIO_COLUMNS},
        funding_sum=np.zeros((t_len, n)) if funding_sum is None else funding_sum,
        funding_ok=np.ones((t_len, n), dtype=bool) if funding_ok is None else funding_ok,
    )


def test_oipx_sign_and_the_zero_return_case() -> None:
    n_days = 12
    symbols = ("AAAUSDT",)
    base = make_panel(symbols, n_days, seed=7)
    # daily log returns r(j) = ln(C / O): positive on days 0-3, negative on 4-6, exactly zero on 7-8, mixed after
    r = np.array([0.01, 0.02, 0.01, 0.03, -0.02, -0.04, -0.03, 0.0, 0.0, 0.05, -0.04, 0.02])
    open_ = np.full((n_days, 1), 100.0)
    close = open_ * np.exp(r)[:, None]
    panel = book.Panel(
        days=base.days,
        symbols=symbols,
        open=open_,
        high=np.maximum(open_, close),
        low=np.minimum(open_, close),
        close=close,
        volume=np.full((n_days, 1), 10.0),
        quote_volume=np.full((n_days, 1), 1000.0),
    )
    oi = np.exp(np.cumsum(np.full((n_days, 1), 0.1), axis=0))
    inp = dummy_inputs(panel, oi=oi)
    scores = feat.scores_from_daily(inp, lookbacks=(1, 3), names=("doi", "oipx"))
    doi1, oipx1 = scores.matrices[("doi", 1)][:, 0], scores.matrices[("oipx", 1)][:, 0]
    np.testing.assert_allclose(doi1[1:], 0.1)
    assert math.isnan(oipx1[0]) and math.isnan(doi1[0])
    np.testing.assert_allclose(oipx1[1:7], 0.1 * np.sign(r[1:7]))
    assert oipx1[7] == 0.0 and oipx1[8] == 0.0  # zero return gives zero, not NaN
    assert oipx1[10] == pytest.approx(-0.1) and oipx1[9] == pytest.approx(0.1)
    # L = 3: the sum of the returns over days t-2..t decides the sign
    oipx3 = scores.matrices[("oipx", 3)][:, 0]
    assert math.isnan(oipx3[2])  # doi needs oi at t - 3
    for t in range(3, n_days):
        assert oipx3[t] == pytest.approx(math.copysign(0.3, r[t - 2 : t + 1].sum()))
    # a missing bar in the window makes the score NaN even though doi exists
    blank = np.zeros((n_days, 1), dtype=bool)
    blank[5, 0] = True
    holes = make_panel(symbols, n_days, seed=7, absent=blank)
    with_hole = dummy_inputs(holes, oi=oi)
    out = feat.scores_from_daily(with_hole, lookbacks=(3,), names=("doi", "oipx"))
    assert np.isnan(out.matrices[("oipx", 3)][5:8, 0]).all()
    assert not np.isnan(out.matrices[("doi", 3)][5:8, 0]).any()


def test_the_eighty_percent_rule_at_its_boundary() -> None:
    n_days = 12
    symbols = ("AAAUSDT",)
    panel = make_panel(symbols, n_days, seed=1)
    column = feat.RATIO_COLUMNS[0]
    # L = 5: 0.8 * 288 * 5 = 1152 rows are needed, exactly 1152 pass and 1151 fail
    counts = np.full((n_days, 1), 288, dtype=np.int64)
    counts[5:10, 0] = [230, 230, 230, 231, 231]
    lncount = {c: counts if c == column else np.full((n_days, 1), 288, dtype=np.int64) for c in feat.RATIO_COLUMNS}
    lnsum = {c: np.full((n_days, 1), 2.0) for c in feat.RATIO_COLUMNS}
    inp = dummy_inputs(panel, lncount=lncount, lnsum=lnsum)
    out = feat.scores_from_daily(inp, lookbacks=(5,), names=("lsrTop",)).matrices[("lsrTop", 5)]
    assert out[9, 0] == pytest.approx(10.0 / 1152)
    counts2 = counts.copy()
    counts2[9, 0] = 230  # 1151 rows
    inp = dummy_inputs(panel, lncount={**lncount, column: counts2}, lnsum=lnsum)
    out = feat.scores_from_daily(inp, lookbacks=(5,), names=("lsrTop",)).matrices[("lsrTop", 5)]
    assert math.isnan(out[9, 0])
    # L = 1: 231 rows of 288 pass (80% is 230.4), 230 fail
    one = np.full((n_days, 1), 288, dtype=np.int64)
    one[3, 0], one[4, 0] = 231, 230
    inp = dummy_inputs(panel, lncount={**lncount, column: one}, lnsum=lnsum)
    out = feat.scores_from_daily(inp, lookbacks=(1,), names=("lsrTop",)).matrices[("lsrTop", 1)]
    assert out[3, 0] == pytest.approx(2.0 / 231) and math.isnan(out[4, 0])
    assert out[2, 0] == pytest.approx(2.0 / 288)
    # a window that starts before the first day has no value even with full counts
    assert math.isnan(feat.scores_from_daily(inp, lookbacks=(5,), names=("lsrTop",)).matrices[("lsrTop", 5)][3, 0])


def test_the_share_constants_are_the_declarations() -> None:
    assert feat.SHARE_NUMERATOR / feat.SHARE_DENOMINATOR == decl.METRICS_MIN_SHARE
    assert decl.METRICS_ROWS_PER_DAY == 288
    assert decl.METRICS_LAG_HOURS == 1 and decl.METRICS_MAX_AGE_HOURS == 1
    assert set(decl.BOOK_SIGNALS) | set(decl.SINGLE_SIGNALS) == set(feat.SIGNAL_NAMES)


def test_no_score_uses_a_value_dated_after_the_decision() -> None:
    base = make_inputs(seed=3)
    other = make_inputs(seed=9)
    scores = feat.scores_from_daily(base)
    t_len = base.panel.open.shape[0]
    for t in (8, 19, 27, 33):
        after = np.arange(t_len) > t

        def splice(a: np.ndarray, b: np.ndarray, after: np.ndarray = after) -> np.ndarray:
            out = a.copy()
            out[after] = b[after]
            return out

        panel = replace_panel(
            base.panel,
            **{
                k: splice(getattr(base.panel, k), getattr(other.panel, k))
                for k in ("open", "high", "low", "close", "volume", "quote_volume")
            },
        )
        perturbed = feat.DailyInputs(
            panel=panel,
            spot_close=splice(base.spot_close, other.spot_close),
            multiplier=base.multiplier,
            oi=splice(base.oi, other.oi),
            lnsum={c: splice(base.lnsum[c], other.lnsum[c]) for c in feat.RATIO_COLUMNS},
            lncount={c: splice(base.lncount[c], other.lncount[c]) for c in feat.RATIO_COLUMNS},
            funding_sum=splice(base.funding_sum, other.funding_sum),
            funding_ok=splice(base.funding_ok, other.funding_ok),
        )
        changed = feat.scores_from_daily(perturbed)
        moved = False
        for key, matrix in scores.matrices.items():
            np.testing.assert_array_equal(
                changed.matrices[key][: t + 1], matrix[: t + 1], err_msg=f"{key} at t = {t} reads a later value"
            )
            moved = moved or not np.array_equal(changed.matrices[key][t + 1 :], matrix[t + 1 :], equal_nan=True)
        assert moved, "the perturbation changed nothing after t, so the test would prove nothing"


def test_signal_matrix_for_every_cell_and_unknown_names() -> None:
    inp = make_inputs()
    scores = feat.scores_from_daily(inp)
    shape = inp.panel.open.shape
    cells = [*decl.expand_book_cells(), *decl.expand_single_cells()]
    assert len(cells) == decl.N_CELLS == 632
    for cell in cells:
        assert feat.signal_matrix(scores, cell.signal, cell.L).shape == shape
    assert feat.signal_matrix(scores, "fund", 1) is scores.matrices[("fund", 1)]
    with pytest.raises(ValueError, match="unknown"):
        feat.signal_matrix(scores, "momentum", 1)
    with pytest.raises(ValueError, match="not computed"):
        feat.signal_matrix(scores, "doi", 14)


def test_daily_inputs_refuse_a_wrong_shape_or_type() -> None:
    inp = make_inputs()
    t_len, n = inp.panel.open.shape
    base = {f.name: getattr(inp, f.name) for f in dataclasses.fields(inp)}
    for field, bad in (
        ("spot_close", np.zeros((t_len, n + 1))),
        ("oi", np.zeros((t_len, n), dtype=np.float32)),
        ("multiplier", np.ones(n + 1)),
        ("multiplier", np.array([1.0, -1000.0, 1.0, np.nan])),
        ("funding_sum", np.where(np.eye(t_len, n, dtype=bool), np.nan, 0.0)),
        ("funding_ok", np.ones((t_len, n))),
    ):
        with pytest.raises(ValueError):
            feat.DailyInputs(**{**base, field: bad})
    with pytest.raises(ValueError, match="lncount"):
        feat.DailyInputs(**{**base, "lncount": {c: np.full((t_len, n), 288.0) for c in feat.RATIO_COLUMNS}})
    with pytest.raises(ValueError, match="lnsum"):
        feat.DailyInputs(**{**base, "lnsum": {feat.RATIO_COLUMNS[0]: np.zeros((t_len, n))}})


# Funding: settlements to daily sums and coverage


def funding_frame(times: list[int], rates: list[float], hours: float = 8.0) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "time": np.array(times, dtype=np.int64),
            "rate": np.array(rates, dtype=np.float64),
            "intervalHours": np.full(len(times), hours),
        }
    )


def round_hour(t: int) -> int:
    return (t + HOUR // 2) // HOUR * HOUR


def test_the_funding_window_excludes_a_settlement_at_the_decision_and_includes_one_at_its_start() -> None:
    n_days = 12
    panel = make_panel(("AAAUSDT",), n_days, seed=0)
    d5 = D0 + 6 * DAY  # D(5), the decision instant of day 5
    start5 = d5 - 3 * DAY  # the start of the window of fund_3 at day 5
    times: list[int] = []
    rates: list[float] = []
    for k in range(0, 12 * 3 + 1):
        t = D0 + k * 8 * HOUR
        rate = 0.0001
        if t == d5:
            t, rate = t + 5, 0.5  # stamped at the decision (a few milliseconds late): rounds to D(5)
        elif t == start5:
            t, rate = t - 20 * 60_000, 0.25  # stamped 20 minutes early: rounds to the window start
        else:
            t += 5
        times.append(t)
        rates.append(rate)
    funding = feat.funding_daily({"AAAUSDT": funding_frame(times, rates)}, panel)
    assert funding.ok.all() and dict(funding.gaps["AAAUSDT"]) == {"a": 0, "b": 0, "c": 0}
    inp = dummy_inputs(panel, funding_sum=funding.sums, funding_ok=funding.ok)
    fund3 = feat.scores_from_daily(inp, lookbacks=(3,), names=("fund",)).matrices[("fund", 3)][:, 0]

    def direct(t: int, length: int) -> float:
        decision = D0 + (t + 1) * DAY
        return (
            sum(r for s, r in zip(times, rates, strict=True) if decision - length * DAY <= round_hour(s) < decision)
            / length
        )

    for t in range(2, n_days):
        assert fund3[t] == pytest.approx(direct(t, 3), rel=1e-12, abs=1e-15)
    # day 5 sees the 0.25 at its window start (and eight 0.0001), and not the 0.5 at D(5)
    assert fund3[5] == pytest.approx((0.25 + 8 * 0.0001) / 3)
    # day 4 sees the 0.25 too, day 6 sees the 0.5 and not the 0.25
    assert fund3[4] == pytest.approx((0.25 + 8 * 0.0001) / 3)
    assert fund3[6] == pytest.approx((0.5 + 8 * 0.0001) / 3)
    assert math.isnan(fund3[1])


def test_a_day_without_settlements_is_a_gap_and_uncovers_the_windows_with_it() -> None:
    n_days = 14
    panel = make_panel(("AAAUSDT",), n_days, seed=0)
    times = [D0 + k * 8 * HOUR for k in range(14 * 3 + 1) if not 7 * 3 <= k < 8 * 3]
    funding = feat.funding_daily({"AAAUSDT": funding_frame(times, [0.0001] * len(times))}, panel)
    assert dict(funding.gaps["AAAUSDT"]) == {"a": 1, "b": 0, "c": 0}
    assert funding.ok[:, 0].tolist() == [d != 7 for d in range(n_days)]
    assert funding.sums[7, 0] == 0.0 and funding.sums[6, 0] == pytest.approx(0.0003)
    inp = dummy_inputs(panel, funding_sum=funding.sums, funding_ok=funding.ok)
    fund3 = feat.scores_from_daily(inp, lookbacks=(3,), names=("fund",)).matrices[("fund", 3)][:, 0]
    assert np.isnan(fund3[7:10]).all() and not np.isnan(fund3[10]) and not np.isnan(fund3[6])


def test_a_day_before_the_first_bar_is_not_a_funding_gap_and_layer_two_applies_the_listing_rule() -> None:
    n_days = 12
    absent = np.zeros((n_days, 1), dtype=bool)
    absent[:3, 0] = True
    panel = make_panel(("AAAUSDT",), n_days, seed=0, absent=absent)
    times = [D0 + k * 8 * HOUR for k in range(12 * 3 + 1)]
    funding = feat.funding_daily({"AAAUSDT": funding_frame(times, [0.0001] * len(times))}, panel)
    # layer 0 holds no listing rule: only the gaps of Amendment 1 uncover a day
    assert funding.ok[:, 0].all() and dict(funding.gaps["AAAUSDT"]) == {"a": 0, "b": 0, "c": 0}
    inp = dummy_inputs(panel, funding_sum=funding.sums, funding_ok=funding.ok)
    fund3 = feat.scores_from_daily(inp, lookbacks=(3,), names=("fund",)).matrices[("fund", 3)][:, 0]
    assert np.isnan(fund3[:5]).all()  # day 3 and 4 would have read days before the listing
    assert fund3[5] == pytest.approx(0.0003)


def test_layer_two_alone_applies_the_listing_rule_on_the_reviews_failing_input() -> None:
    # one coin, 8 days, no bar on days 0 to 2, funding sum 3e-4 on the bar days, funding_ok true everywhere
    n_days = 8
    absent = np.zeros((n_days, 1), dtype=bool)
    absent[:3, 0] = True
    panel = make_panel(("AAAUSDT",), n_days, seed=0, absent=absent)
    sums = np.where(absent, 0.0, 3e-4)
    inp = dummy_inputs(panel, funding_sum=sums, funding_ok=np.ones((n_days, 1), dtype=bool))
    scores = feat.scores_from_daily(inp, lookbacks=(1, 3), names=("fund", "fdelta"))
    fund3 = scores.matrices[("fund", 3)][:, 0]
    np.testing.assert_allclose(fund3, [NAN, NAN, NAN, NAN, NAN, 3e-4, 3e-4, 3e-4], rtol=1e-12, equal_nan=True)
    # L = 1: the window is the day itself, so the level exists from the first bar day
    fund1 = scores.matrices[("fund", 1)][:, 0]
    np.testing.assert_allclose(fund1, [NAN, NAN, NAN, 3e-4, 3e-4, 3e-4, 3e-4, 3e-4], rtol=1e-12, equal_nan=True)
    # fdelta_L is NaN up to f + 2L - 2 (f = 3): L = 3 gives NaN through day 7, L = 1 through day 3
    assert np.isnan(scores.matrices[("fdelta", 3)][:, 0]).all()
    fdelta1 = scores.matrices[("fdelta", 1)][:, 0]
    np.testing.assert_allclose(fdelta1, [NAN, NAN, NAN, NAN, 0.0, 0.0, 0.0, 0.0], atol=1e-18, equal_nan=True)


def test_the_listing_rule_changes_nothing_for_a_coin_listed_before_the_panel_and_a_coin_with_no_bar_has_no_level() -> (
    None
):
    n_days = 40
    absent = np.zeros((n_days, 3), dtype=bool)
    absent[:, 2] = True  # no bar on the panel at all
    panel = make_panel(("AAAUSDT", "BBBUSDT", "CCCUSDT"), n_days, seed=2, absent=absent)
    rng = np.random.default_rng(5)
    sums = rng.normal(0.0, 3e-4, (n_days, 3))
    inp = dummy_inputs(panel, funding_sum=sums)
    scores = feat.scores_from_daily(inp, names=("fund", "fdelta"))
    for length in (1, 7, 30):
        fund = scores.matrices[("fund", length)]
        for t in range(n_days):
            for i in (0, 1):
                want = sums[t - length + 1 : t + 1, i].mean() if t - length + 1 >= 0 else NAN
                assert (math.isnan(fund[t, i]) and math.isnan(want)) or fund[t, i] == pytest.approx(want, rel=1e-12)
        assert np.isnan(fund[:, 2]).all() and np.isnan(scores.matrices[("fdelta", length)][:, 2]).all()
    # fdelta exists at 2L - 1 days from the start for a coin that was listed before the panel
    assert np.isfinite(scores.matrices[("fdelta", 7)][13, 0]) and np.isnan(scores.matrices[("fdelta", 7)][12, 0])


def test_funding_gap_info_overrides_the_reference_bars_and_a_coin_without_a_frame_has_no_cover() -> None:
    panel = make_panel(("AAAUSDT", "BBBUSDT"), 6, seed=0)
    times = [D0 + k * 8 * HOUR for k in range(6 * 3 + 1)]
    frames = {"AAAUSDT": funding_frame(times, [0.0001] * len(times))}
    funding = feat.funding_daily(frames, panel)
    assert funding.ok[:, 0].all() and not funding.ok[:, 1].any()
    assert dict(funding.gaps["BBBUSDT"])["b"] == 1
    # reference bars that end earlier (the last close at day 4) move the end gap: three settlements stop at day 2
    short = {"AAAUSDT": funding_frame(times[:9], [0.0001] * 9)}
    assert feat.funding_daily(short, panel).ok[:, 0].tolist() == [True, True, True, False, False, False]
    shifted = feat.funding_daily(short, panel, {"AAAUSDT": (D0, D0 + 4 * DAY)})
    assert shifted.ok[:, 0].tolist() == [True, True, True, False, False, True]
    with pytest.raises(ValueError, match="column"):
        feat.funding_daily({"AAAUSDT": pd.DataFrame({"time": [D0], "rate": [0.0]})}, panel)
    with pytest.raises(ValueError, match="finite"):
        feat.funding_daily({"AAAUSDT": funding_frame([D0], [math.nan])}, panel)


def test_funding_daily_refuses_a_settlement_of_2025_and_accepts_the_last_allowed_one() -> None:
    n_days = 3
    base = EXPLORE_END_MS - n_days * DAY
    panel = replace_panel(make_panel(("AAAUSDT",), n_days, seed=0), days=base + np.arange(n_days, dtype=np.int64) * DAY)
    times = [base + k * 8 * HOUR for k in range(n_days * 3)]
    assert round_hour(times[-1]) == EXPLORE_END_MS - 8 * HOUR
    allowed = [*times, EXPLORE_END_MS - HOUR + 5]  # rounds to 2024-12-31 23:00 UTC
    funding = feat.funding_daily({"AAAUSDT": funding_frame(allowed, [0.0001] * len(allowed))}, panel)
    assert funding.sums[-1, 0] == pytest.approx(0.0004)
    late = [*times, 1_735_689_600_000]  # 2025-01-01 00:00 UTC
    with pytest.raises(ValueError, match="2025"):
        feat.funding_daily({"AAAUSDT": funding_frame(late, [0.0001] * len(late))}, panel)
    rounds_up = [*times, EXPLORE_END_MS - 20 * 60_000]  # 23:40 on 2024-12-31 rounds to 2025-01-01 00:00
    with pytest.raises(ValueError, match="2025"):
        feat.funding_daily({"AAAUSDT": funding_frame(rounds_up, [0.0001] * len(rounds_up))}, panel)


def test_a_panel_with_a_day_at_or_after_2025_is_refused_by_every_entry_point() -> None:
    n_days = 3
    ok_days = EXPLORE_END_MS - n_days * DAY + np.arange(n_days, dtype=np.int64) * DAY
    late_days = ok_days + DAY  # the last day opens at 2025-01-01 00:00 UTC
    assert int(ok_days[-1]) == EXPLORE_END_MS - DAY and int(late_days[-1]) == EXPLORE_END_MS
    good = replace_panel(make_panel(("AAAUSDT",), n_days, seed=0), days=ok_days)
    bad = replace_panel(make_panel(("AAAUSDT",), n_days, seed=0), days=late_days)
    feat.decision_instants(ok_days)
    feat.funding_daily({}, good)
    dummy_inputs(good)
    with pytest.raises(ValueError, match="2025"):
        feat.decision_instants(late_days)
    with pytest.raises(ValueError, match="2025"):
        feat.metrics_cutoffs(late_days)
    with pytest.raises(ValueError, match="2025"):
        feat.locked_metrics_days([], ("AAAUSDT",), late_days)
    with pytest.raises(ValueError, match="2025"):
        feat.coin_daily_metrics(metrics_frame(np.empty(0, dtype=np.int64)), late_days)
    with pytest.raises(ValueError, match="2025"):
        feat.funding_daily({}, bad)
    with pytest.raises(ValueError, match="2025"):
        feat.spot_close_matrix({}, {}, bad)
    with pytest.raises(ValueError, match="2025"):
        dummy_inputs(bad)


# The two layers together against a direct computation on rows (the specification's unit test)


def build_world() -> dict[str, object]:
    n_days = 40
    symbols = ("AAAUSDT", "BBBUSDT", "CCCUSDT")
    rng = np.random.default_rng(11)
    absent = np.zeros((n_days, 3), dtype=bool)
    absent[12, 1] = True
    absent[:3, 2] = True
    panel = make_panel(symbols, n_days, seed=5, absent=absent)
    pairs = {
        "AAAUSDT": feat.Pair("AAAUSDT", "AAASPOT", 1, "same", False),
        "BBBUSDT": feat.Pair("BBBUSDT", "BBBSPOT", 1000, "prefix", False),
    }
    spot_frames = {}
    for i, perp in enumerate(symbols[:2]):
        pair = pairs[perp]
        b = rng.normal(0.0, 0.01, n_days)
        close = panel.close[:, i] / (pair.multiplier * np.exp(b))
        close = np.where(np.isnan(close), 50.0, close)  # a spot bar exists even where the perp has none
        volume = np.full(n_days, 10.0)
        open_, high, low = close.copy(), close * 1.01, close * 0.99
        if perp == "BBBUSDT":  # one flat empty bar: missing
            open_[9], high[9], low[9], close[9], volume[9] = 7.0, 7.0, 7.0, 7.0, 0.0
        keep = np.ones(n_days, dtype=bool)
        if perp == "AAAUSDT":
            keep[7] = False  # no spot bar on day 7
        spot_frames[pair.spot] = pd.DataFrame(
            {
                "openTime": panel.days[keep],
                "open": open_[keep],
                "high": high[keep],
                "low": low[keep],
                "close": close[keep],
                "volume": volume[keep],
            }
        )
    start, end = D0 - 2 * DAY, cutoff(n_days - 1)
    metrics = {}
    for symbol in symbols:
        times = regular_times(start, end)
        n = len(times)
        oi = np.exp(10.0 + np.cumsum(rng.normal(0.0, 0.001, n)))
        oi[rng.random(n) < 0.01] = np.nan
        ratios = {c: np.exp(rng.normal(0.0, 0.3, n)) for c in feat.RATIO_COLUMNS}
        drop = 0.12 if symbol == "CCCUSDT" else 0.03
        bad = 0.08 if symbol == "CCCUSDT" else 0.03
        for c in feat.RATIO_COLUMNS:
            hit = rng.random(n) < bad
            ratios[c][hit] = rng.choice([0.0, -1.0, np.nan, np.inf], int(hit.sum()))
        keep = rng.random(n) >= drop
        if symbol == "BBBUSDT":
            keep &= ~((times >= D0 + 10 * DAY) & (times < D0 + 14 * DAY))
        frame = metrics_frame(times, openInterest=oi, **ratios)[keep].reset_index(drop=True)
        if symbol == "AAAUSDT":  # five off-grid rows with absurd values
            extra = metrics_frame(
                frame["time"].to_numpy()[100:105] + 60_000, openInterest=1e12, topTraderPositionRatio=1e12
            )
            frame = pd.concat([frame, extra], ignore_index=True)
        metrics[symbol] = frame
    funding_frames = {}
    for symbol in symbols:
        first = D0 + (3 * DAY if symbol == "CCCUSDT" else 0)
        times = [first + k * 8 * HOUR for k in range((D0 + n_days * DAY - first) // (8 * HOUR) + 1)]
        if symbol == "AAAUSDT":
            times = [t for t in times if not D0 + 20 * DAY <= t < D0 + 21 * DAY]
        jitter = rng.integers(0, 50, len(times))
        funding_frames[symbol] = funding_frame(
            [t + int(j) for t, j in zip(times, jitter, strict=True)], list(rng.normal(0.0, 1e-4, len(times)))
        )
    return {
        "n_days": n_days,
        "symbols": symbols,
        "panel": panel,
        "pairs": pairs,
        "spot_frames": spot_frames,
        "metrics": metrics,
        "funding": funding_frames,
        "first_bar": {"AAAUSDT": 0, "BBBUSDT": 0, "CCCUSDT": 3},
        "dropped_funding_days": {"AAAUSDT": {20}, "BBBUSDT": set(), "CCCUSDT": set()},
    }


def test_the_two_layers_equal_a_direct_computation_on_rows() -> None:
    world = build_world()
    panel: book.Panel = world["panel"]  # type: ignore[assignment]
    symbols: tuple[str, ...] = world["symbols"]  # type: ignore[assignment]
    pairs: dict[str, feat.Pair] = world["pairs"]  # type: ignore[assignment]
    metrics: dict[str, pd.DataFrame] = world["metrics"]  # type: ignore[assignment]
    funding_frames: dict[str, pd.DataFrame] = world["funding"]  # type: ignore[assignment]
    first_bar: dict[str, int] = world["first_bar"]  # type: ignore[assignment]
    dropped: dict[str, set[int]] = world["dropped_funding_days"]  # type: ignore[assignment]

    daily, counts = feat.daily_metrics(metrics, symbols, panel.days)
    assert counts["AAAUSDT"]["offGridRows"] == 5 and counts["BBBUSDT"]["offGridRows"] == 0
    assert counts["AAAUSDT"]["rows"] == len(metrics["AAAUSDT"])
    funding = feat.funding_daily(funding_frames, panel)
    assert not funding.ok[20, 0] and funding.ok[19, 0] and funding.ok[21, 0]
    assert dict(funding.gaps["AAAUSDT"]) == {"a": 1, "b": 0, "c": 0}
    assert funding.ok[:, 2].all()  # the listing rule is layer 2's, not a coverage flag
    spot = feat.spot_close_matrix(world["spot_frames"], pairs, panel)  # type: ignore[arg-type]
    assert math.isnan(spot[7, 0]) and math.isnan(spot[9, 1]) and np.isnan(spot[:, 2]).all()
    inp = feat.daily_inputs(panel, spot, feat.multiplier_vector(pairs, symbols), daily, funding)
    scores = feat.scores_from_daily(inp)

    # direct computation, loops over rows, settlements and days
    rows = {}
    for symbol, frame in metrics.items():
        on_grid = frame[frame["time"] % FIVE == 0]
        columns = [on_grid[c].to_numpy() for c in ("time", "openInterest", *feat.RATIO_COLUMNS)]
        rows[symbol] = sorted((int(t), *map(float, rest)) for t, *rest in zip(*columns, strict=True))
    settlements = {
        s: [(int(t), float(r)) for t, r in zip(f["time"], f["rate"], strict=True)] for s, f in funding_frames.items()
    }
    spot_by_day = {}
    for pair in pairs.values():
        f = world["spot_frames"][pair.spot]  # type: ignore[index]
        spot_by_day[pair.perp] = {
            (int(t) - D0) // DAY: float(c)
            for t, c, v, o, h, lo in zip(
                f["openTime"], f["close"], f["volume"], f["open"], f["high"], f["low"], strict=True
            )
            if not (v == 0.0 and o == h == lo == c)
        }

    def last_oi(symbol: str, instant: int) -> float:
        best = None
        for row in rows[symbol]:
            if row[0] <= instant and (best is None or row[0] > best[0]):
                best = row
        if best is None or instant - best[0] > HOUR:
            return NAN
        v = best[1]
        return v if math.isfinite(v) and v > 0.0 else NAN

    def ratio_mean(symbol: str, k: int, instant: int, length: int) -> float:
        logs = [
            math.log(row[2 + k])
            for row in rows[symbol]
            if instant - length * DAY < row[0] <= instant and math.isfinite(row[2 + k]) and row[2 + k] > 0.0
        ]
        return sum(logs) / len(logs) if len(logs) * 5 >= 4 * 288 * length else NAN

    def basis_day(i: int, j: int) -> float:
        symbol = symbols[i]
        if symbol not in pairs or j not in spot_by_day[symbol] or not math.isfinite(panel.close[j, i]):
            return NAN
        b = math.log(float(panel.close[j, i]) / (pairs[symbol].multiplier * spot_by_day[symbol][j]))
        return NAN if abs(b) > LN2 else b

    def basis(i: int, t: int, length: int) -> float:
        if t - length + 1 < 0:
            return NAN
        values = [basis_day(i, j) for j in range(t - length + 1, t + 1)]
        return NAN if any(math.isnan(v) for v in values) else sum(values) / length

    def fund(i: int, t: int, length: int) -> float:
        symbol = symbols[i]
        if t - length + 1 < 0 or not math.isfinite(panel.open[t, i]):
            return NAN
        for j in range(t - length + 1, t + 1):
            if j < first_bar[symbol] or j in dropped[symbol]:
                return NAN
        decision = D0 + (t + 1) * DAY
        total = sum(r for s, r in settlements[symbol] if decision - length * DAY <= round_hour(s) < decision)
        return total / length

    def direct(name: str, i: int, t: int, length: int) -> float:
        symbol = symbols[i]
        instant = D0 + (t + 1) * DAY - HOUR
        if name == "fund":
            return fund(i, t, length)
        if name == "fdelta":
            a, b = fund(i, t, length), fund(i, t - length, length) if t - length >= 0 else NAN
            return NAN if math.isnan(a) or math.isnan(b) else a - b
        if name == "basis":
            return basis(i, t, length)
        if name == "bchg":
            a, b = basis(i, t, length), basis(i, t - length, length) if t - length >= 0 else NAN
            return NAN if math.isnan(a) or math.isnan(b) else a - b
        if name in ("doi", "oipx"):
            if t - length < 0:  # the open interest of T(t - L) is not a daily value of the panel
                return NAN
            a, b = last_oi(symbol, instant), last_oi(symbol, instant - length * DAY)
            if math.isnan(a) or math.isnan(b):
                return NAN
            value = math.log(a / b)
            if name == "doi":
                return value
            total = 0.0
            for j in range(t - length + 1, t + 1):
                o, c = float(panel.open[j, i]), float(panel.close[j, i])
                if math.isnan(o) or math.isnan(c):
                    return NAN
                total += math.log(c / o)
            return value * float((total > 0.0) - (total < 0.0))
        if t - length + 1 < 0:  # the window reaches before the first day of the panel
            return NAN
        k = ("lsrTop", "lsrGlobal", "taker").index(name)
        return ratio_mean(symbol, k, instant, length)

    checked = 0
    finite = {name: 0 for name in feat.SIGNAL_NAMES}
    for t in (0, 7, 13, 14, 21, 30, 39):
        for i in range(3):
            for length in (1, 7, 30):
                for name in feat.SIGNAL_NAMES:
                    got = scores.matrices[(name, length)][t, i]
                    want = direct(name, i, t, length)
                    if math.isnan(want):
                        assert math.isnan(got), f"{name} L{length} t{t} coin {i}: {got} against NaN"
                    else:
                        assert got == pytest.approx(want, rel=1e-9, abs=1e-12), f"{name} L{length} t{t} coin {i}"
                        finite[name] += 1
                    checked += 1
    assert checked == 7 * 3 * 3 * 9
    assert all(count >= 5 for count in finite.values()), finite
    # the coin with no pair has no basis, the coin that is 80% short has fewer ratio values than the others
    assert np.isnan(scores.matrices[("basis", 1)][:, 2]).all()


# Spot closes and the pairs file


def test_spot_close_matrix_handles_flat_bars_missing_symbols_and_bad_prices() -> None:
    panel = make_panel(("AAAUSDT", "BBBUSDT"), 5, seed=0)
    pairs = {"AAAUSDT": feat.Pair("AAAUSDT", "AAASPOT", 1, "same", False)}
    days = panel.days
    frame = pd.DataFrame(
        {
            "openTime": [days[0] - DAY, days[0], days[1], days[2], days[4], days[4] + DAY],
            "open": [9.0, 10.0, 11.0, 12.0, 14.0, 15.0],
            "high": [9.0, 10.5, 11.5, 12.0, 14.5, 15.0],
            "low": [9.0, 9.5, 10.5, 12.0, 13.5, 15.0],
            "close": [9.0, 10.2, 11.2, 12.0, 14.2, 15.0],
            "volume": [1.0, 1.0, 1.0, 0.0, 1.0, 1.0],
        }
    )
    out = feat.spot_close_matrix({"AAASPOT": frame}, pairs, panel)
    assert out[:, 0].tolist()[:2] == [10.2, 11.2]
    assert math.isnan(out[2, 0]) and math.isnan(out[3, 0]) and out[4, 0] == 14.2
    assert np.isnan(out[:, 1]).all()
    bad = frame.copy()
    bad.loc[1, "close"] = -1.0
    with pytest.raises(ValueError, match="close"):
        feat.spot_close_matrix({"AAASPOT": bad}, pairs, panel)
    with pytest.raises(ValueError, match="duplicate"):
        feat.spot_close_matrix({"AAASPOT": pd.concat([frame, frame.iloc[[1]]])}, pairs, panel)


def test_the_committed_pairs_file_passes_and_a_changed_copy_is_refused(tmp_path: Path) -> None:
    pairs = feat.read_pairs()
    assert len(pairs) == 345
    assert pairs["1000BONKUSDT"] == feat.Pair("1000BONKUSDT", "BONKUSDT", 1000, "prefix", False)
    assert {p.multiplier for p in pairs.values()} <= {1, 1000, 1_000_000}
    vector = feat.multiplier_vector(pairs, ("1000BONKUSDT", "BTCUSDT", "NOSUCHUSDT"))
    assert vector[0] == 1000.0 and vector[1] == 1.0 and math.isnan(vector[2])
    raw = decl.PAIRS_PATH.read_bytes()
    copy = tmp_path / "pairs.json"
    copy.write_bytes(raw)
    assert len(feat.read_pairs(copy)) == 345
    assert b'"multiplier": 1000,' in raw
    copy.write_bytes(raw.replace(b'"multiplier": 1000,', b'"multiplier": 100,', 1))
    with pytest.raises(ValueError, match="sha256"):
        feat.read_pairs(copy)
    copy.write_bytes(raw + b"\n")
    with pytest.raises(ValueError, match="sha256"):
        feat.read_pairs(copy)


# Source rules


def test_the_module_imports_public_names_only_and_opens_only_the_pairs_file() -> None:
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("sandbox.studies")
            assert not any(a.name.startswith("_") for a in node.names), ast.dump(node)
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith("sandbox.studies") for a in node.names)
        if isinstance(node, ast.Attribute):
            assert not node.attr.startswith("_") or node.attr.startswith("__"), f"underscore attribute {node.attr}"
    readers = []
    for function in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        for node in ast.walk(function):
            # a call only: `panel.open` is a field of the panel and not a file open
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("read_bytes", "read_text", "open", "read_csv", "read_parquet")
            ):
                readers.append(function.name)
    assert set(readers) == {"read_pairs"}
