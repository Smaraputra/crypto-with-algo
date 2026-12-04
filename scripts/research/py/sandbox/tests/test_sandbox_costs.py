"""Tests for sandbox.costs point-in-time volume rankings and slippage tiers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from sandbox.costs import (
    BINANCE_FUTURES_MAKER_FEE,
    BINANCE_FUTURES_TAKER_FEE,
    COIN_SLIPPAGE_BPS,
    DAY_MS,
    RANK_COLUMNS,
    coin_slippage_bps,
    cost_per_side,
    monthly_volume_ranks,
    rank_at,
    slippage_bps,
    tier_slippage_bps,
)

_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)


def _utc_ms(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> int:
    dt = datetime(year, month, day, hour, minute, second, tzinfo=UTC)
    return int((dt - _EPOCH_UTC) // timedelta(milliseconds=1))


def _daily_rows(
    symbol: str,
    start_ms: int,
    count: int,
    *,
    volume: float = 10.0,
    quote_volume: float | list[float] = 100.0,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for i in range(count):
        qv = quote_volume[i] if isinstance(quote_volume, list) else quote_volume
        rows.append(
            {
                "symbol": symbol,
                "openTime": start_ms + i * DAY_MS,
                "volume": volume,
                "quoteVolume": qv,
            }
        )
    return rows


def test_reexports_match_r4_costs() -> None:
    assert BINANCE_FUTURES_MAKER_FEE == 0.0002
    assert BINANCE_FUTURES_TAKER_FEE == 0.0005
    assert "BTCUSDT" in COIN_SLIPPAGE_BPS
    assert coin_slippage_bps("BTCUSDT") == 1.0


@pytest.mark.parametrize(
    ("rank", "expected"),
    [
        (1, 2.0),
        (10, 2.0),
        (11, 5.0),
        (25, 5.0),
        (26, 10.0),
        (50, 10.0),
        (np.int64(1), 2.0),
        (np.float64(25.0), 5.0),
    ],
)
def test_tier_slippage_bps_valid_tiers(rank: object, expected: float) -> None:
    assert tier_slippage_bps(rank, tail_bps=None) == expected
    assert tier_slippage_bps(rank, tail_bps=10.0) == expected


@pytest.mark.parametrize("rank", [51, None, float("nan"), np.float64("nan")])
def test_tier_slippage_bps_tail_required_and_used(rank: object) -> None:
    with pytest.raises(ValueError, match="tail_bps"):
        tier_slippage_bps(rank, tail_bps=None)
    assert tier_slippage_bps(rank, tail_bps=25.0) == 25.0


@pytest.mark.parametrize("bad_rank", [0, -1, 1.5, True, False, np.bool_(True), "3", float("inf")])
def test_tier_slippage_bps_refuses_bad_ranks(bad_rank: object) -> None:
    with pytest.raises(ValueError):
        tier_slippage_bps(bad_rank, tail_bps=25.0)


@pytest.mark.parametrize("bad_tail", [5.0, 9.99, float("nan"), float("inf"), True])
def test_tier_slippage_bps_refuses_bad_tail_even_inside_tier(bad_tail: object) -> None:
    with pytest.raises(ValueError):
        tier_slippage_bps(1, tail_bps=bad_tail)


def test_slippage_bps_signal_coins_ignore_rank() -> None:
    assert slippage_bps("BTCUSDT", 40, tail_bps=None) == 1.0
    assert slippage_bps("ADAUSDT", None, tail_bps=None) == 5.0
    assert slippage_bps("XYZUSDT", 15, tail_bps=None) == 5.0
    with pytest.raises(ValueError):
        slippage_bps("BTCUSDT", 1, tail_bps=5.0)


def test_cost_per_side_and_fee_refusals() -> None:
    assert cost_per_side("BTCUSDT", None, fee=0.0005, tail_bps=None) == pytest.approx(0.0006)
    assert cost_per_side("XYZUSDT", 12, fee=0.001, tail_bps=None) == pytest.approx(0.0015)
    assert cost_per_side("XYZUSDT", 1, fee=0.0, tail_bps=None) == pytest.approx(0.0002)

    for bad_fee in (-0.0001, 0.01, True, False, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            cost_per_side("BTCUSDT", None, fee=bad_fee, tail_bps=None)

    with pytest.raises(TypeError):
        cost_per_side("BTCUSDT", None, tail_bps=None)


def test_monthly_volume_ranks_jan_feb_2024() -> None:
    jan_01 = _utc_ms(2024, 1, 1)
    feb_01 = _utc_ms(2024, 2, 1)
    mar_01 = _utc_ms(2024, 3, 1)

    rows = (
        _daily_rows("A", jan_01 + DAY_MS, 30, quote_volume=100.0)
        + _daily_rows("A", feb_01, 29, quote_volume=100.0)
        + _daily_rows("B", jan_01 + DAY_MS, 30, quote_volume=300.0)
        + _daily_rows("B", feb_01, 29, quote_volume=300.0)
        + _daily_rows("C", jan_01 + 12 * DAY_MS, 19, quote_volume=1000.0)
        + _daily_rows("C", feb_01, 29, quote_volume=1000.0)
    )
    daily = pd.DataFrame(rows)
    daily_orig = daily.copy()

    ranks = monthly_volume_ranks(daily)
    pd.testing.assert_frame_equal(daily, daily_orig)

    assert tuple(ranks.columns) == RANK_COLUMNS
    assert ranks.attrs["closes"] == [feb_01, mar_01]
    assert all(type(c) is int for c in ranks.attrs["closes"])

    feb_ranks = ranks[ranks["closeMs"] == feb_01].reset_index(drop=True)
    assert feb_ranks["symbol"].tolist() == ["B", "A"]
    assert feb_ranks["rank"].tolist() == [1, 2]
    assert feb_ranks["medianQuoteVolume"].tolist() == [300.0, 100.0]

    mar_ranks = ranks[ranks["closeMs"] == mar_01].reset_index(drop=True)
    assert mar_ranks["symbol"].tolist() == ["C", "B", "A"]
    assert mar_ranks["rank"].tolist() == [1, 2, 3]
    assert mar_ranks["medianQuoteVolume"].tolist() == [1000.0, 300.0, 100.0]


def test_monthly_volume_ranks_window_edges() -> None:
    jan_01 = _utc_ms(2024, 1, 1)
    jan_02 = _utc_ms(2024, 1, 2)
    feb_01 = _utc_ms(2024, 2, 1)

    base_rows = _daily_rows("A", jan_02, 30, quote_volume=100.0) + _daily_rows("B", jan_02, 30, quote_volume=300.0)
    edge_rows = (
        base_rows
        + _daily_rows("A", jan_01, 1, quote_volume=1_000_000.0)  # openTime == C - 31 days
        + _daily_rows("A", feb_01, 1, quote_volume=1_000_000.0)  # openTime == C, closes after C
    )

    base_ranks = monthly_volume_ranks(pd.DataFrame(base_rows))
    edge_ranks = monthly_volume_ranks(pd.DataFrame(edge_rows))

    pd.testing.assert_frame_equal(base_ranks, edge_ranks)
    assert base_ranks.attrs["closes"] == [feb_01]
    assert edge_ranks.attrs["closes"] == [feb_01]


def test_zero_volume_and_nan_quote_volume_do_not_count() -> None:
    jan_02 = _utc_ms(2024, 1, 2)
    feb_01 = _utc_ms(2024, 2, 1)

    # A has 20 traded bars. B has 18 traded bars plus 5 zero-volume and 5 NaN quoteVolume bars.
    rows = (
        _daily_rows("A", jan_02, 20, quote_volume=200.0)
        + _daily_rows("B", jan_02, 18, quote_volume=500.0)
        + _daily_rows("B", jan_02 + 18 * DAY_MS, 5, volume=0.0, quote_volume=999.0)
        + _daily_rows("B", jan_02 + 23 * DAY_MS, 5, volume=10.0, quote_volume=float("nan"))
        + _daily_rows("C", jan_02, 20, quote_volume=100.0)
        + _daily_rows("C", jan_02 + 20 * DAY_MS, 5, volume=0.0, quote_volume=9999.0)
        + _daily_rows("C", jan_02 + 25 * DAY_MS, 5, volume=10.0, quote_volume=float("nan"))
    )
    ranks = monthly_volume_ranks(pd.DataFrame(rows))

    assert ranks.attrs["closes"] == [feb_01]
    assert ranks["symbol"].tolist() == ["A", "C"]
    assert ranks["rank"].tolist() == [1, 2]
    assert ranks["medianQuoteVolume"].tolist() == [200.0, 100.0]


def test_ties_and_even_median() -> None:
    jan_12 = _utc_ms(2024, 1, 12)  # 20 bars end on January 31, so the data reaches the February close
    feb_01 = _utc_ms(2024, 2, 1)

    even_qvs = [float((i + 1) * 10) for i in range(20)]  # middle two are 100.0 and 110.0 -> 105.0
    rows = _daily_rows("BETA", jan_12, 20, quote_volume=even_qvs) + _daily_rows("ALPHA", jan_12, 20, quote_volume=105.0)
    ranks = monthly_volume_ranks(pd.DataFrame(rows))

    assert ranks.attrs["closes"] == [feb_01]
    assert ranks["symbol"].tolist() == ["ALPHA", "BETA"]
    assert ranks["rank"].tolist() == [1, 2]
    assert ranks["medianQuoteVolume"].tolist() == [105.0, 105.0]


def test_rank_at_boundaries_dropout_expiry_and_unsorted_order() -> None:
    jan_02 = _utc_ms(2024, 1, 2)
    feb_01 = _utc_ms(2024, 2, 1)
    mar_01 = _utc_ms(2024, 3, 1)
    apr_01 = _utc_ms(2024, 4, 1)

    # A trades 30 days in Jan (rank 2) and only 10 days in Feb (drops out at Mar 1).
    # B trades all of Jan and Feb (rank 1 at both closes).
    rows = (
        _daily_rows("A", jan_02, 30, quote_volume=100.0)
        + _daily_rows("A", feb_01, 10, quote_volume=500.0)
        + _daily_rows("B", jan_02, 30, quote_volume=300.0)
        + _daily_rows("B", feb_01, 29, quote_volume=300.0)
    )
    ranks = monthly_volume_ranks(pd.DataFrame(rows))

    query_times = [
        _utc_ms(2024, 2, 15, 12),  # mid-month
        apr_01,  # first day of month after last close
        feb_01 - 1,  # just before first close
        mar_01,  # next close where A dropped out
        feb_01,  # exactly at first close
    ]
    got_a = rank_at(ranks, "A", query_times)
    assert got_a.dtype == np.float64
    assert got_a[0] == 2.0
    assert np.isnan(got_a[1])
    assert np.isnan(got_a[2])
    assert np.isnan(got_a[3])
    assert got_a[4] == 2.0

    got_b = rank_at(ranks, "B", query_times)
    assert got_b[0] == 1.0
    assert np.isnan(got_b[1])
    assert np.isnan(got_b[2])
    assert got_b[3] == 1.0
    assert got_b[4] == 1.0

    no_attrs = ranks.copy()
    no_attrs.attrs = {}
    with pytest.raises(ValueError, match="closes"):
        rank_at(no_attrs, "A", [feb_01])


def test_causality_appending_future_bars_changes_no_earlier_rank() -> None:
    jan_01 = _utc_ms(2024, 1, 1)
    feb_01 = _utc_ms(2024, 2, 1)

    base = pd.DataFrame(
        _daily_rows("A", jan_01, 31, quote_volume=100.0) + _daily_rows("B", jan_01, 31, quote_volume=200.0)
    )
    future = pd.DataFrame(
        _daily_rows("A", feb_01, 29, quote_volume=9999.0) + _daily_rows("C", feb_01, 29, quote_volume=5000.0)
    )
    extended = pd.concat([base, future], ignore_index=True)

    ranks_base = monthly_volume_ranks(base)
    ranks_ext = monthly_volume_ranks(extended)

    early_ext = ranks_ext[ranks_ext["closeMs"] <= feb_01].reset_index(drop=True)
    pd.testing.assert_frame_equal(ranks_base, early_ext)


def test_monthly_volume_ranks_refusals_and_empty_input() -> None:
    jan_01 = _utc_ms(2024, 1, 1)

    dup = pd.DataFrame(
        [
            {"symbol": "A", "openTime": jan_01, "volume": 1.0, "quoteVolume": 10.0},
            {"symbol": "A", "openTime": jan_01, "volume": 2.0, "quoteVolume": 20.0},
        ]
    )
    with pytest.raises(ValueError, match="duplicate"):
        monthly_volume_ranks(dup)

    misaligned = pd.DataFrame([{"symbol": "A", "openTime": jan_01 + 3_600_000, "volume": 1.0, "quoteVolume": 10.0}])
    with pytest.raises(ValueError, match="DAY_MS"):
        monthly_volume_ranks(misaligned)

    missing_col = pd.DataFrame([{"symbol": "A", "openTime": jan_01, "volume": 1.0}])
    with pytest.raises(ValueError, match="quoteVolume"):
        monthly_volume_ranks(missing_col)

    empty = pd.DataFrame(columns=["symbol", "openTime", "volume", "quoteVolume"])
    empty_res = monthly_volume_ranks(empty)
    assert len(empty_res) == 0
    assert tuple(empty_res.columns) == RANK_COLUMNS
    assert empty_res.attrs["closes"] == []
