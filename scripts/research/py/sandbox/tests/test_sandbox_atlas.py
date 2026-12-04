"""Tests for sandbox.atlas (per bar returns, Tables 1 to 3, the band of Table 4)."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from sandbox.atlas import (
    DEFINITION_COLUMNS,
    LATENESS_SIGNALS,
    SHAPE_FEATURES,
    against_band,
    bar_returns,
    catalogue,
    jaccard,
    lateness_summary,
    outside_share_consistent,
    pooled_per_bar,
    shape_stats,
    state_masks,
    table1,
    table2,
    table2_full,
    table3_lateness,
    table3_overlap,
)
from sandbox.measures import HOUR_MS, rule_trades
from sandbox.surrogates import BLOCK_BARS, joint_surrogates

T0 = 1_704_067_200_000  # 2024-01-01 00:00 UTC
NEW_YEAR_2025 = 1_735_689_600_000
_EPISODE_FIELDS = (
    "symbol",
    "definition",
    "parameter",
    "sign",
    "startIdx",
    "knownIdx",
    "endIdx",
    "complete",
    "sizeLog",
    "sizeAtr",
    "year",
)


def _episodes(rows: list[tuple]) -> pd.DataFrame:
    """Hand made episodes, one tuple per row in the order of _EPISODE_FIELDS."""
    frame = pd.DataFrame(rows, columns=list(_EPISODE_FIELDS))
    frame["bars"] = frame["endIdx"] - frame["startIdx"] + 1
    return frame


def _sized_episodes() -> pd.DataFrame:
    return _episodes(
        [
            ("X", "D2", 20, 1, 0, 0, 9, True, 0.10, 1.0, 2024),
            ("X", "D2", 20, -1, 20, 20, 39, True, -0.30, -3.0, 2024),
            ("X", "D2", 20, 1, 100, 100, 139, True, -0.05, -0.5, 2025),
            ("X", "D2", 20, 1, 8000, 8000, 8765, False, 5.0, 50.0, 2025),
            ("Y", "D2", 20, -1, 5, 5, 34, True, 0.20, 2.0, 2025),
        ]
    )


def _overlap_episodes() -> pd.DataFrame:
    return _episodes(
        [
            ("X", "D2", 20, 1, 1, 1, 4, True, 0.1, 1.0, 2024),
            ("X", "D2", 20, -1, 4, 4, 6, True, -0.1, -1.0, 2024),
            ("X", "D4", 20, 1, 3, 3, 5, True, 0.1, 1.0, 2024),
            ("X", "D4", 20, -1, 6, 6, 8, False, -0.1, -1.0, 2024),
            ("Y", "D2", 20, 1, 0, 0, 1, True, 0.1, 1.0, 2024),
            ("Y", "D4", 20, -1, 0, 0, 2, True, -0.1, -1.0, 2024),
        ]
    )


def _row(frame: pd.DataFrame, **keys: object) -> pd.Series:
    selected = frame
    for column, value in keys.items():
        selected = selected[selected[column] == value]
    assert len(selected) == 1, keys
    return selected.iloc[0]


def _assert_figures(row: pd.Series, expected: dict[str, float]) -> None:
    for column, value in expected.items():
        assert float(row[column]) == pytest.approx(value, abs=1e-12, nan_ok=True), column


def _quartiles(bars: tuple, size_log: tuple, size_atr: tuple) -> dict[str, float]:
    named = (("bars", bars), ("sizeLog", size_log), ("sizeAtr", size_atr))
    return {f"{name}P{q}": value for name, values in named for q, value in zip((25, 50, 75), values, strict=True)}


# 1. Per bar returns.


def test_1_bar_returns_long_short_and_marked_trade() -> None:
    bars = pd.DataFrame(
        {
            "openTime": T0 + np.arange(6, dtype=np.int64) * HOUR_MS,
            "open": [100.0, 102.0, 101.0, 105.0, 104.0, 108.0],
            "close": [101.0, 103.0, 100.0, 106.0, 107.0, 110.0],
        }
    )
    episodes = pd.DataFrame(
        {"sign": [1, -1, 1], "knownIdx": [0, 2, 3], "endIdx": [2, 3, 5], "complete": [True, True, False]}
    )
    trades, dropped = rule_trades(episodes, bars, HOUR_MS, mark_open_at_end=True)
    assert dropped == 0
    assert trades["entryIdx"].tolist() == [1, 3, 4]
    assert trades["exitIdx"].tolist() == [3, 4, 5]
    assert trades["markedOpen"].tolist() == [False, False, True]

    result = bar_returns(trades, bars, 0.001)

    assert list(result.columns) == ["openTime", "gross", "cost", "longNet", "shortNet"]
    assert result["openTime"].dtype == np.dtype("int64")
    np.testing.assert_array_equal(result["openTime"].to_numpy(), bars["openTime"].to_numpy())
    first_long = [math.log(101.0 / 102.0), math.log(105.0 / 101.0)]
    short = -math.log(104.0 / 105.0)
    marked = [math.log(108.0 / 104.0), math.log(110.0 / 108.0)]
    expected_gross = [0.0, first_long[0], first_long[1], short, marked[0], marked[1]]
    assert result["gross"].tolist() == pytest.approx(expected_gross, abs=1e-12)
    assert result["cost"].tolist() == pytest.approx([0.0, 0.001, 0.0, 0.002, 0.002, 0.001], abs=1e-12)
    expected_long = [0.0, first_long[0] - 0.001, first_long[1], -0.001, marked[0] - 0.001, marked[1] - 0.001]
    assert result["longNet"].tolist() == pytest.approx(expected_long, abs=1e-12)
    assert result["shortNet"].tolist() == pytest.approx([0.0, 0.0, 0.0, short - 0.001, -0.001, 0.0], abs=1e-12)
    np.testing.assert_allclose(
        result["gross"] - result["cost"], result["longNet"] + result["shortNet"], rtol=0.0, atol=1e-15
    )

    for position in range(len(trades)):
        alone = bar_returns(trades.iloc[[position]], bars, 0.001)
        assert float(alone["gross"].sum()) == pytest.approx(float(trades["gross"].iloc[position]), abs=1e-12)
        assert float(alone["cost"].sum()) == pytest.approx(0.002, abs=1e-15)

    flat = bar_returns(trades.iloc[:0], bars, 0.001)
    assert (flat[["gross", "cost", "longNet", "shortNet"]].to_numpy() == 0.0).all()

    with pytest.raises(ValueError):
        bar_returns(trades, bars, -0.001)
    with pytest.raises(ValueError):
        bar_returns(trades, bars, math.nan)
    # A marked trade that does not end on the last bar belongs to another series.
    longer = pd.concat([bars, bars.tail(1).assign(openTime=T0 + 6 * HOUR_MS)], ignore_index=True)
    with pytest.raises(ValueError):
        bar_returns(trades, longer, 0.001)


# 2. Pooling.


def test_2_pooled_per_bar_across_a_year_boundary() -> None:
    first = pd.DataFrame(
        {
            "openTime": np.array([NEW_YEAR_2025 - 2 * HOUR_MS, NEW_YEAR_2025 - HOUR_MS, NEW_YEAR_2025]),
            "gross": [0.01, 0.02, 0.03],
            "cost": [0.001, 0.0, 0.001],
            "longNet": [0.009, 0.02, 0.0],
            "shortNet": [0.0, 0.0, 0.029],
        }
    )
    second = pd.DataFrame(
        {
            "openTime": np.array([NEW_YEAR_2025 - HOUR_MS, NEW_YEAR_2025]),
            "gross": [-0.04, 0.05],
            "cost": [0.002, 0.0],
            "longNet": [0.0, 0.05],
            "shortNet": [-0.042, 0.0],
        }
    )

    pooled = pooled_per_bar([first, second])

    assert set(pooled) == {"bars", "gross", "net", "longNet", "shortNet", "years"}
    assert pooled["bars"] == 5
    assert pooled["gross"] == pytest.approx(0.07 / 5, abs=1e-15)
    assert pooled["net"] == pytest.approx(0.066 / 5, abs=1e-15)
    assert pooled["longNet"] == pytest.approx(0.079 / 5, abs=1e-15)
    assert pooled["shortNet"] == pytest.approx(-0.013 / 5, abs=1e-15)
    assert [(year, bars) for year, bars, _, _ in pooled["years"]] == [(2024, 3), (2025, 2)]
    assert pooled["years"][0][2:] == pytest.approx((-0.01 / 3, -0.013 / 3), abs=1e-15)
    assert pooled["years"][1][2:] == pytest.approx((0.08 / 2, 0.079 / 2), abs=1e-15)

    with pytest.raises(ValueError):
        pooled_per_bar([])
    with pytest.raises(ValueError):
        pooled_per_bar([first.iloc[:0]])


# 3. States and overlap.


def test_3_state_masks_jaccard_and_overlap() -> None:
    episodes = _overlap_episodes()
    of_x = state_masks(episodes[episodes["symbol"] == "X"], 10)
    of_y = state_masks(episodes[episodes["symbol"] == "Y"], 5)

    assert tuple(of_x) == DEFINITION_COLUMNS
    up, down = of_x["D2_20"]
    assert up.dtype == np.dtype("bool")
    assert np.flatnonzero(up).tolist() == [1, 2, 3, 4]
    assert np.flatnonzero(down).tolist() == [4, 5, 6]
    # The unfinished episode still covers its bars.
    assert np.flatnonzero(of_x["D4_20"][1]).tolist() == [6, 7, 8]
    assert not of_x["D1_2"][0].any()
    assert not of_x["D1_2"][1].any()

    # X: same side at bars 3, 4 and 6 of the bars 1 .. 8. Y: never the same side on bars 0 .. 2.
    assert jaccard(of_x["D2_20"], of_x["D4_20"]) == pytest.approx(3 / 8, abs=1e-15)
    assert jaccard(of_y["D2_20"], of_y["D4_20"]) == 0.0
    assert math.isnan(jaccard(of_x["D1_2"], of_x["D1_4"]))

    overlap = table3_overlap(episodes, {"X": 10, "Y": 5})
    assert len(overlap) == len(DEFINITION_COLUMNS) * (len(DEFINITION_COLUMNS) - 1) // 2
    pair = _row(overlap, definitionA="D2_20", definitionB="D4_20")
    assert (pair["barsBoth"], pair["barsEither"]) == (3, 11)
    assert pair["jaccard"] == pytest.approx(3 / 11, abs=1e-15)
    empty = _row(overlap, definitionA="D1_2", definitionB="D1_4")
    assert empty["barsEither"] == 0
    assert math.isnan(empty["jaccard"])
    one_side = _row(overlap, definitionA="D1_2", definitionB="D2_20")
    assert (one_side["barsBoth"], one_side["barsEither"]) == (0, 8)

    # Bar 4 is both up and down, so the three shares of X add to more than 1.
    shares = _row(table1(episodes, {"X": 10, "Y": 5}, "1h"), definition="D2_20", symbol="X")
    _assert_figures(shares, {"shareUp": 0.4, "shareDown": 0.3, "shareNeither": 0.4})

    with pytest.raises(ValueError):
        state_masks(episodes, 10)
    with pytest.raises(ValueError):
        state_masks(episodes[episodes["symbol"] == "X"], 8)
    with pytest.raises(ValueError):
        table3_overlap(episodes, {"X": 10})


# 4. Tables 1 and 2.


def test_4_table1_complete_episodes_shares_and_per_year() -> None:
    # 8766 hourly bars are one year of 365.25 days.
    result = table1(_sized_episodes(), {"X": 8766, "Y": 17532}, "1h")

    assert len(result) == len(DEFINITION_COLUMNS) * 3
    assert (result["timeframe"] == "1h").all()

    of_x = _row(result, definition="D2_20", symbol="X")
    assert of_x["episodes"] == 4
    _assert_figures(of_x, {"perYear": 4.0, "shareUp": 816 / 8766, "shareDown": 20 / 8766})
    _assert_figures(of_x, {"shareNeither": 7930 / 8766})
    # The unfinished fourth episode is counted but left out of the quartiles.
    _assert_figures(of_x, _quartiles((15.0, 20.0, 30.0), (0.025, 0.10, 0.20), (0.25, 1.0, 2.0)))

    of_y = _row(result, definition="D2_20", symbol="Y")
    assert of_y["episodes"] == 1
    _assert_figures(of_y, {"perYear": 0.5, "shareUp": 0.0, "shareDown": 30 / 17532, "shareNeither": 17502 / 17532})
    # A short episode in a rising market has a negative size in its own direction.
    _assert_figures(of_y, _quartiles((30.0, 30.0, 30.0), (-0.20, -0.20, -0.20), (-2.0, -2.0, -2.0)))

    pooled = _row(result, definition="D2_20", symbol="ALL")
    assert pooled["episodes"] == 5
    _assert_figures(pooled, {"perYear": 5 / 3, "shareUp": 816 / 26298, "shareDown": 50 / 26298})
    _assert_figures(pooled, {"shareNeither": 25432 / 26298})
    _assert_figures(pooled, _quartiles((17.5, 25.0, 32.5), (-0.0875, 0.025, 0.15), (-0.875, 0.25, 1.5)))

    absent = _row(result, definition="D1_2", symbol="ALL")
    assert absent["episodes"] == 0
    _assert_figures(absent, {"perYear": 0.0, "shareNeither": 1.0, "barsP50": math.nan, "sizeLogP50": math.nan})


def test_4_table2_by_year_and_tercile() -> None:
    result = table2(_sized_episodes(), np.array([1.0, 1.0, 3.0, np.nan, 3.0]))

    assert (result["definition"] == "D2_20").all()
    assert list(zip(result["group"], result["value"], strict=True)) == [
        ("year", 2024),
        ("year", 2025),
        ("volTercile", -1),
        ("volTercile", 1),
        ("volTercile", 3),
    ]

    early = _row(result, group="year", value=2024)
    assert early["episodes"] == 2
    _assert_figures(early, {"barsP50": 15.0, "sizeLogP50": 0.2, "sizeAtrP50": 2.0})

    late = _row(result, group="year", value=2025)
    assert late["episodes"] == 3
    _assert_figures(late, {"barsP25": 32.5, "barsP50": 35.0, "barsP75": 37.5, "sizeLogP50": -0.125})

    unknown = _row(result, group="volTercile", value=-1)
    assert unknown["episodes"] == 1
    _assert_figures(unknown, {"barsP50": math.nan, "sizeLogP50": math.nan, "sizeAtrP50": math.nan})

    low = _row(result, group="volTercile", value=1)
    assert low["episodes"] == 2
    _assert_figures(low, {"barsP50": 15.0, "sizeLogP50": 0.2})

    high = _row(result, group="volTercile", value=3)
    assert high["episodes"] == 2
    _assert_figures(high, {"barsP50": 35.0, "sizeLogP50": -0.125})

    with pytest.raises(ValueError):
        table2(_sized_episodes(), np.array([1.0, 1.0]))
    with pytest.raises(ValueError):
        table2(_sized_episodes(), np.array([1.0, 1.0, 4.0, 1.0, 1.0]))


# 5. Lateness.


def test_5_table3_lateness_and_summary() -> None:
    close_x = [90.0, 95.0, 100.0, 105.0, 110.0, 115.0, 120.0, 130.0, 135.0, 140.0, 150.0, 145.0]
    close_y = [100.0, 98.0, 95.0, 90.0, 85.0, 80.0]
    episodes = _episodes(
        [
            ("X", "D1", 4, 1, 2, 4, 10, True, 0.4, 4.0, 2024),
            ("X", "D1", 4, -1, 10, 11, 11, False, -0.03, -0.3, 2024),
            ("X", "D1", 2, 1, 0, 1, 10, True, 0.5, 5.0, 2024),
            ("X", "D2", 20, 1, 8, 8, 11, True, 0.1, 1.0, 2024),
            ("X", "D2", 20, 1, 6, 6, 7, True, 0.1, 1.0, 2024),
            ("X", "D2", 55, 1, 1, 1, 9, True, 0.1, 1.0, 2024),
            ("X", "D4", 20, -1, 5, 5, 9, True, -0.1, -1.0, 2024),
            ("X", "D4", 50, 1, 11, 11, 11, False, 0.0, 0.0, 2024),
            ("X", "D5", 1, 1, 10, 10, 10, True, 0.1, 1.0, 2024),
            ("X", "D5", 3, 1, 0, 2, 3, False, 0.1, 1.0, 2024),
            ("Y", "D1", 4, -1, 0, 3, 5, True, -0.22, -2.0, 2024),
        ]
    )
    bars = {"X": pd.DataFrame({"close": close_x}), "Y": pd.DataFrame({"close": close_y})}

    result = table3_lateness(episodes, bars)

    assert list(result.columns) == [
        "symbol",
        "legStartIdx",
        "legEndIdx",
        "sign",
        "signal",
        "delayBars",
        "shareAhead",
    ]
    # Only the complete D1 legs with k = 4, one row per signal.
    assert result["symbol"].tolist() == ["X"] * len(LATENESS_SIGNALS) + ["Y"] * len(LATENESS_SIGNALS)
    of_x = result[result["symbol"] == "X"]
    assert of_x["signal"].tolist() == list(LATENESS_SIGNALS)
    assert (of_x["legStartIdx"] == 2).all()
    assert (of_x["legEndIdx"] == 10).all()
    assert (of_x["sign"] == 1).all()

    whole = math.log(150.0 / 100.0)
    expected = {
        "confirm": (2.0, math.log(150.0 / 110.0) / whole),
        "D2_20": (4.0, math.log(150.0 / 120.0) / whole),  # the first of the two entries inside the leg
        "D2_55": (math.nan, math.nan),  # known before the pivot
        "D4_20": (math.nan, math.nan),  # the opposite sign
        "D4_50": (math.nan, math.nan),  # known after the end of the leg
        "D5_1": (8.0, 0.0),  # on the last bar of the leg
        "D5_3": (0.0, 1.0),  # on the pivot
        "D5_6": (math.nan, math.nan),  # no episode at all
    }
    for signal, (delay, share) in expected.items():
        _assert_figures(_row(of_x, signal=signal), {"delayBars": delay, "shareAhead": share})

    down = _row(result, symbol="Y", signal="confirm")
    assert down["sign"] == -1
    down_share = math.log(80.0 / 90.0) / math.log(80.0 / 100.0)
    _assert_figures(down, {"delayBars": 3.0, "shareAhead": down_share})

    summary = lateness_summary(result)
    assert summary["signal"].tolist() == list(LATENESS_SIGNALS)
    assert (summary["legs"] == 2).all()
    both = _row(summary, signal="confirm")
    assert both["missed"] == 0
    middle_share = (expected["confirm"][1] + down_share) / 2.0
    _assert_figures(both, {"medianDelayBars": 2.5, "medianShareAhead": middle_share})
    one = _row(summary, signal="D2_20")
    assert one["missed"] == 1
    _assert_figures(one, {"medianDelayBars": 4.0, "medianShareAhead": expected["D2_20"][1]})
    none = _row(summary, signal="D5_6")
    assert none["missed"] == 2
    _assert_figures(none, {"medianDelayBars": math.nan, "medianShareAhead": math.nan})


# 6. Table 4 pieces.


def test_6_shape_stats() -> None:
    result = shape_stats(_sized_episodes())

    assert list(result.columns) == ["symbol", "definition", "feature", "value"]
    assert len(result) == 2 * len(DEFINITION_COLUMNS) * len(SHAPE_FEATURES)

    of_x = result[(result["symbol"] == "X") & (result["definition"] == "D2_20")]
    assert of_x["feature"].tolist() == list(SHAPE_FEATURES)
    # All four are counted. The percentiles use bars [10, 20, 40] and own sizes [-0.05, 0.10, 0.30].
    expected = [4.0, 20.0, 36.0, 39.6, 0.10, 0.26, 0.296]
    assert of_x["value"].tolist() == pytest.approx(expected, abs=1e-12)

    absent = result[(result["symbol"] == "X") & (result["definition"] == "D1_2")]
    assert absent["value"].iloc[0] == 0.0
    assert absent["value"].iloc[1:].isna().all()


def test_6_against_band() -> None:
    nan = math.nan
    spread = [float(i) for i in range(21)]  # median 10, 5th percentile 1, 95th percentile 19
    cases = {
        # name: (symbol, feature, real value, the 21 draw values)
        "above": ("X", "count", 28.0, spread),
        "below": ("X", "sizeP50", -8.0, spread),
        "edge": ("X", "durP90", 19.0, spread),
        "flat": ("X", "durP99", 6.0, [5.0] * 21),
        "no draws": ("X", "sizeP90", 1.0, [nan] * 21),
        "zero median": ("X", "sizeP99", 0.0, [nan] * 10 + [0.0] * 11),
        "no real": ("Y", "count", nan, spread),
    }

    def _stats(values: list[float]) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "symbol": [case[0] for case in cases.values()],
                "definition": "D2_20",
                "feature": [case[1] for case in cases.values()],
                "value": values,
            }
        )

    real = _stats([case[2] for case in cases.values()])
    draws = [_stats([case[3][i] for case in cases.values()]) for i in range(21)]

    result = against_band(real, draws)

    assert list(result.columns) == [
        "symbol",
        "definition",
        "feature",
        "real",
        "surrogateMedian",
        "low",
        "high",
        "ratio",
        "outside",
        "distance",
        "draws",
    ]
    assert result["symbol"].tolist() == real["symbol"].tolist()
    assert result["feature"].tolist() == real["feature"].tolist()
    assert result["outside"].dtype == np.dtype("bool")
    assert result["outside"].tolist() == [True, True, False, True, False, False, False]
    assert result["draws"].tolist() == [21, 21, 21, 21, 0, 11, 21]
    columns = ("surrogateMedian", "low", "high", "ratio", "distance")
    expected = [
        (10.0, 1.0, 19.0, 2.8, 0.5),
        (10.0, 1.0, 19.0, -0.8, 0.5),
        (10.0, 1.0, 19.0, 1.9, 0.0),
        (5.0, 5.0, 5.0, 1.2, math.inf),
        (nan, nan, nan, nan, nan),
        (0.0, 0.0, 0.0, nan, 0.0),
        (10.0, 1.0, 19.0, nan, nan),
    ]
    for position, figures in enumerate(expected):
        _assert_figures(result.iloc[position], dict(zip(columns, figures, strict=True)))

    with pytest.raises(ValueError):
        against_band(real, [])
    with pytest.raises(ValueError):
        against_band(pd.concat([real, real]), draws)


def test_6_outside_share_consistent() -> None:
    consistent, p = outside_share_consistent(10, 100)
    assert consistent is True
    # 10 of 100 is the most likely outcome, so every outcome counts towards its p value.
    assert p == pytest.approx(1.0, abs=1e-9)

    for n_outside in (30, 0):
        consistent, p = outside_share_consistent(n_outside, 100)
        assert consistent is False
        assert 0.0 < p < 0.01

    # Outcomes 0, 1, 2 of two fair trials have 0.25, 0.5, 0.25: both ends count for an observed 0.
    consistent, p = outside_share_consistent(0, 2, expected=0.5)
    assert consistent is True
    assert p == pytest.approx(0.5, abs=1e-12)

    # Thousands of rows do not overflow.
    assert outside_share_consistent(400, 4000)[0] is True
    assert outside_share_consistent(600, 4000)[0] is False

    with pytest.raises(ValueError):
        outside_share_consistent(0, 0)
    with pytest.raises(ValueError):
        outside_share_consistent(3, 2)


# 7. A random walk against its own surrogates.


def _random_walk(n: int, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.005, size=n)))
    opens = np.concatenate((close[:1], close[:-1]))
    high = np.maximum(opens, close) * np.exp(np.abs(rng.normal(0.0, 0.002, size=n)))
    low = np.minimum(opens, close) * np.exp(-np.abs(rng.normal(0.0, 0.002, size=n)))
    volume = rng.uniform(10.0, 1000.0, size=n)
    return pd.DataFrame(
        {
            "openTime": T0 + np.arange(n, dtype=np.int64) * HOUR_MS,
            "open": opens,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
            "quoteVolume": volume * close,
            "trades": np.full(n, 100.0),
            "takerBuyVolume": volume * 0.5,
        }
    )


def test_7_a_random_walk_stays_inside_its_surrogate_band_about_as_often_as_chance() -> None:
    """One symbol, 4000 hourly bars and 200 draws, the full length the study brief asks for."""
    bars = _random_walk(4000, seed=20261201)
    real = shape_stats(catalogue({"WALK": bars}, "1h")[0])

    rng = np.random.default_rng(1)
    draws = []
    for _ in range(200):
        surrogates, _ = joint_surrogates({"WALK": bars}, HOUR_MS, BLOCK_BARS["1h"], rng)
        draws.append(shape_stats(catalogue(surrogates, "1h")[0]))
    band = against_band(real, draws)

    assert len(band) == len(DEFINITION_COLUMNS) * len(SHAPE_FEATURES)
    n_outside = int(band["outside"].sum())
    consistent, p = outside_share_consistent(n_outside, len(band))
    assert consistent, f"{n_outside} of {len(band)} rows outside the band, p = {p:.4g}"


def test_7_catalogue_columns_and_missing_threshold_counts() -> None:
    bars = _random_walk(400, seed=3)

    episodes, without_threshold = catalogue({"B": bars, "A": bars}, "1h")

    assert list(episodes.columns[:4]) == ["symbol", "timeframe", "definition", "parameter"]
    assert episodes["symbol"].unique().tolist() == ["A", "B"]
    assert (episodes["timeframe"] == "1h").all()
    assert list(without_threshold.columns) == ["symbol", "timeframe", "parameter", "barsWithoutThreshold"]
    assert list(without_threshold.itertuples(index=False, name=None)) == [
        (symbol, "1h", w, missing) for symbol in ("A", "B") for w, missing in ((1, 251), (3, 253), (6, 256))
    ]

    with pytest.raises(ValueError):
        catalogue({"A": bars}, "7h")
    with pytest.raises(ValueError):
        catalogue({}, "1h")


def test_8_a_confirmation_after_the_extreme_still_counts() -> None:
    # The leg runs from bar 0 to its extreme at bar 2 and is confirmed one bar later, below the extreme.
    close = [100.0, 104.0, 110.0, 108.0]
    episodes = _episodes([("Z", "D1", 4, 1, 0, 3, 2, True, 0.095, 1.0, 2024)])

    result = table3_lateness(episodes, {"Z": pd.DataFrame({"close": close})})

    confirm = _row(result, signal="confirm")
    _assert_figures(confirm, {"delayBars": 3.0, "shareAhead": 0.0})
    assert result[result["signal"] != "confirm"]["delayBars"].isna().all()


def test_8_shape_stats_counts_zero_for_an_expected_symbol_without_episodes() -> None:
    result = shape_stats(_sized_episodes(), symbols_expected=["X", "EMPTY"])

    assert len(result) == 3 * len(DEFINITION_COLUMNS) * len(SHAPE_FEATURES)
    empty = result[result["symbol"] == "EMPTY"]
    assert (empty[empty["feature"] == "count"]["value"] == 0.0).all()
    assert empty[empty["feature"] != "count"]["value"].isna().all()


def test_9_table2_full_shares_and_counts_by_year_and_tercile() -> None:
    # Ten hourly bars, five in 2024 and five in 2025, and one up state over bars 3 to 6.
    episodes = _episodes([("X", "D2", 20, 1, 3, 3, 6, True, 0.1, 1.0, 2024)])
    groups = {"X": {"year": np.array([2024] * 5 + [2025] * 5), "volTercile": np.array([-1] * 2 + [1] * 8)}}

    result = table2_full(episodes, np.array([1.0]), groups, "1h")

    first = _row(result, definition="D2_20", group="year", value=2024)
    assert first["exposureBars"] == 5
    assert first["episodes"] == 1
    _assert_figures(first, {"shareUp": 0.4, "shareDown": 0.0, "shareNeither": 0.6, "barsP50": 4.0})
    assert first["perYear"] == pytest.approx(365.25 * 24 / 5)

    # A year with bars and no episode keeps its row.
    second = _row(result, definition="D2_20", group="year", value=2025)
    assert second["episodes"] == 0
    assert second["perYear"] == 0.0
    _assert_figures(second, {"shareUp": 0.4, "shareNeither": 0.6, "barsP50": math.nan})

    calm = _row(result, definition="D2_20", group="volTercile", value=1)
    assert calm["exposureBars"] == 8
    _assert_figures(calm, {"shareUp": 0.5})
    unknown = _row(result, definition="D2_20", group="volTercile", value=-1)
    assert unknown["episodes"] == 0
    assert len(result) == 4 * len(DEFINITION_COLUMNS)
