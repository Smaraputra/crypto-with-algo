"""Tests for horizon.st1.searchtwins (draft 15 exact rules of the search)."""

import math
from fractions import Fraction

import numpy as np
import pytest

from horizon.st1.searchdata import (
    DAY_MS,
    DAY_S,
    E8_SCALE,
    HOUR_S,
    PREFIX_S,
    TOTAL_S,
    Day,
    days_from_chunks,
    price_to_e8,
)
from horizon.st1.searchreplay import Order, Rest, Tape, TapeShortError, hold, rest, result_bp
from horizon.st1.searchsignals import KIND_LAID, KIND_TOUCH, FundingHistory, posting_valid
from horizon.st1.searchtwins import (
    Parent,
    Twin,
    cell,
    draws,
    excess,
    fill_figures,
    find_twins,
    hour_widths,
    posting_on_tape,
    thirds,
    twin_order,
)

BASE_MS = 1_675_209_600_000  # 2023-02-01T00:00:00Z
BASE_S = BASE_MS // 1_000
TEN_DAYS_MS = 10 * DAY_MS
EMPTY_FUNDING = FundingHistory(times_ms=np.array([], dtype=np.int64), rates=np.array([], dtype=np.float64))
STEP_CENT = 1_000_000  # 0.01
STEP_NICKEL = 5_000_000  # 0.05
STEP_MIL = 100_000  # 0.001

# (rt_ms, price, buyer_crossed, gap)
TradeRow = tuple[int, float, bool, bool]
# (rt_ms, price, qty, buyer_crossed, gap)
QtyRow = tuple[int, float, float, bool, bool]


def _mirror_rows(rows: list[TradeRow], pivot: float = 200.0) -> list[TradeRow]:
    return [(t, round(pivot - p, 8), not bc, g) for t, p, bc, g in rows]


def _mirror_qty_rows(rows: list[QtyRow], pivot: float = 200.0) -> list[QtyRow]:
    return [(t, round(pivot - p, 8), q, not bc, g) for t, p, q, bc, g in rows]


def _make_tape(
    rows: list[TradeRow],
    *,
    is_buy: bool = True,
    pivot: float = 200.0,
    part_end_ms: int = BASE_MS + TEN_DAYS_MS,
    loaded_end_ms: int | None = None,
) -> Tape:
    use = rows if is_buy else _mirror_rows(rows, pivot=pivot)
    if loaded_end_ms is None:
        loaded_end_ms = part_end_ms
    if not use:
        return Tape(
            rt=np.array([], dtype=np.int64),
            price=np.array([], dtype=np.float64),
            buyer_crossed=np.array([], dtype=np.bool_),
            gap=np.array([], dtype=np.bool_),
            loaded_end_ms=loaded_end_ms,
            part_end_ms=part_end_ms,
        )
    return Tape(
        rt=np.array([r[0] for r in use], dtype=np.int64),
        price=np.array([r[1] for r in use], dtype=np.float64),
        buyer_crossed=np.array([r[2] for r in use], dtype=np.bool_),
        gap=np.array([r[3] for r in use], dtype=np.bool_),
        loaded_end_ms=loaded_end_ms,
        part_end_ms=part_end_ms,
    )


def _make_qty_tape(
    rows: list[QtyRow],
    *,
    is_buy: bool = True,
    pivot: float = 200.0,
    part_end_ms: int = BASE_MS + TEN_DAYS_MS,
) -> tuple[Tape, np.ndarray]:
    use = rows if is_buy else _mirror_qty_rows(rows, pivot=pivot)
    tape = Tape(
        rt=np.array([r[0] for r in use], dtype=np.int64),
        price=np.array([r[1] for r in use], dtype=np.float64),
        buyer_crossed=np.array([r[3] for r in use], dtype=np.bool_),
        gap=np.array([r[4] for r in use], dtype=np.bool_),
        loaded_end_ms=part_end_ms,
        part_end_ms=part_end_ms,
    )
    qty = np.array([r[2] for r in use], dtype=np.float64)
    return tape, qty


def _rows_to_chunk(rows: list[TradeRow]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    ids: list[int] = []
    cur_id = 1
    for _t, _p, _bc, is_gap in rows:
        if is_gap:
            cur_id += 5
        ids.append(cur_id)
        cur_id += 1
    return (
        np.array(ids, dtype=np.int64),
        np.array([r[0] for r in rows], dtype=np.int64),
        np.array([r[1] for r in rows], dtype=np.float64),
        np.ones(len(rows), dtype=np.float64),
        np.array([not r[2] for r in rows], dtype=np.bool_),  # buyer_maker = ~buyer_crossed
    )


def _posting_rows_touch(u: int, price: float, *, is_buy: bool = True) -> list[TradeRow]:
    t = u * 1_000
    if is_buy:
        return [(t - 200, round(price + 0.01, 8), True, False), (t - 100, price, False, False)]
    return [(t - 200, round(price - 0.01, 8), False, False), (t - 100, price, True, False)]


def _filling_block_touch(u: int, *, delay_ms: int = 1_000, exit_ms_off: int = 2_500) -> list[TradeRow]:
    """Long-side trades around second `u` that post at 100.00, fill at `A`, and hit target 101.00."""
    t = u * 1_000
    return [
        (t - 200, 100.01, True, False),
        (t - 100, 100.00, False, False),
        (t + delay_ms, 99.99, False, False),
        (t + delay_ms + exit_ms_off, 101.01, True, False),
    ]


def _touch_parent(s: int, *, is_buy: bool = True) -> Parent:
    if is_buy:
        return Parent(
            coin_idx=0,
            is_buy=True,
            s=s,
            kind=KIND_TOUCH,
            rest_s=60,
            price=100.00,
            target=101.00,
            stop=99.50,
            take_back=None,
            p_s=100.00,
        )
    return Parent(
        coin_idx=0,
        is_buy=False,
        s=s,
        kind=KIND_TOUCH,
        rest_s=60,
        price=100.00,
        target=99.00,
        stop=100.50,
        take_back=None,
        p_s=100.00,
    )


def _laid_posting_rows(u: int, p_u: float, *, is_buy: bool) -> list[TradeRow]:
    t = u * 1_000
    if is_buy:
        return [
            (t - 300, p_u - 1.0, False, False),
            (t - 200, p_u + 1.0, True, False),
            (t - 100, p_u, False, False),
        ]
    return [
        (t - 300, p_u - 1.0, False, False),
        (t - 200, p_u + 1.0, True, False),
        (t - 100, p_u, True, False),
    ]


def _make_empty_day(start_s: int, high: np.ndarray, low: np.ndarray) -> Day:
    z_f = np.zeros(TOTAL_S, dtype=np.float64)
    z_i = np.zeros(TOTAL_S, dtype=np.int64)
    n_f = np.full(TOTAL_S, math.nan, dtype=np.float64)
    e_i = np.empty(0, dtype=np.int64)
    e_f = np.empty(0, dtype=np.float64)
    e_b = np.empty(0, dtype=np.bool_)
    return Day(
        symbol="BTCUSDT",
        start_s=start_s,
        base_s=start_s - PREFIX_S,
        last_price=n_f,
        high=high,
        low=low,
        buy_val=z_f,
        sell_val=z_f,
        trade_count=z_i,
        last_buy_price=n_f,
        last_buy_rt=z_i,
        last_sell_price=n_f,
        last_sell_rt=z_i,
        last_gap_rt=z_i,
        trade_rt=e_i,
        trade_price=e_f,
        trade_value=e_f,
        trade_buyer_crossed=e_b,
        u={},
        v={},
        d_bp=20.0,
        step_e8=STEP_CENT,
        box_widths=np.full(720, math.nan, dtype=np.float64),
        flow_fast=n_f,
        flow_mid=n_f,
        flow_slow=n_f,
        prev_daily=None,
    )


# ---------------------------------------------------------------------------
# 1. WIDTHS
# ---------------------------------------------------------------------------


def test_hour_widths_exact_and_boundaries() -> None:
    u = BASE_S + 5_000
    rows: list[TradeRow] = [
        # 5.00 to 5.02 in [BASE_S - 3600, BASE_S) -> width 39.99999999999915 at BASE_S
        (BASE_MS - 3_600_000, 5.00, False, False),
        (BASE_MS - 3_599_000, 5.02, True, False),
        # Boundary test at u: 1000*(u-3600) counts, 1000*u does not.
        ((u - 3_600) * 1_000, 11.00, False, False),
        ((u - 1_800) * 1_000, 10.00, True, False),
        (u * 1_000, 12.00, True, False),
    ]
    day = list(
        days_from_chunks([_rows_to_chunk(rows)], symbol="TEST", warm_start_ms=BASE_MS - DAY_MS, end_ms=BASE_MS + DAY_MS)
    )[1]
    widths = hour_widths(day)

    assert widths.shape == (DAY_S,)
    assert widths.dtype == np.float64
    assert widths[0] == 39.99999999999915
    assert widths[1] == 0.0  # 5.00 left [BASE_S - 3599, BASE_S + 1), only 5.02 remains
    assert widths[1_000] == 0.0  # empty hour
    assert widths[5_000] == 1_000.0  # 11.00 and 10.00; 12.00 at 1000*u excluded
    assert widths[5_001] == 2_000.0  # 10.00 and 12.00; 11.00 left the window


def test_hour_widths_all_seconds_against_slow_loop() -> None:
    rng = np.random.default_rng(68710)
    offsets = np.sort(rng.integers(-4_000, DAY_S, size=180))
    prices = np.round(rng.uniform(10.0, 20.0, size=180), 2)
    rows: list[TradeRow] = [
        (BASE_MS + int(off) * 1_000 + int(rng.integers(0, 1_000)), float(px), bool(i % 2 == 0), False)
        for i, (off, px) in enumerate(zip(offsets, prices, strict=True))
    ]
    # Add a long quiet hole so many windows are empty.
    rows = [r for r in rows if not (BASE_MS + 30_000_000 <= r[0] < BASE_MS + 36_000_000)]

    day = list(
        days_from_chunks([_rows_to_chunk(rows)], symbol="TEST", warm_start_ms=BASE_MS - DAY_MS, end_ms=BASE_MS + DAY_MS)
    )[1]
    got = hour_widths(day)

    rts = [r[0] for r in rows]
    pxs = [r[1] for r in rows]
    n = len(rows)
    lo = 0
    hi = 0
    expected = np.zeros(DAY_S, dtype=np.float64)
    for sec_idx in range(DAY_S):
        u_ms = (BASE_S + sec_idx) * 1_000
        start_ms = u_ms - HOUR_S * 1_000
        while hi < n and rts[hi] < u_ms:
            hi += 1
        while lo < hi and rts[lo] < start_ms:
            lo += 1
        if lo < hi:
            w_slice = pxs[lo:hi]
            w_hi = max(w_slice)
            w_lo = min(w_slice)
            expected[sec_idx] = 10_000.0 * (w_hi - w_lo) / w_lo

    assert np.array_equal(got, expected)


# ---------------------------------------------------------------------------
# 2. THIRDS
# ---------------------------------------------------------------------------


def test_thirds_sizes_ties_and_non_finite() -> None:
    t9 = thirds(np.array([9.0, 1.0, 8.0, 2.0, 7.0, 3.0, 6.0, 4.0, 5.0]))
    assert t9.dtype == np.int8
    assert np.array_equal(t9, np.array([2, 0, 2, 0, 2, 0, 1, 1, 1], dtype=np.int8))
    assert (int(np.sum(t9 == 0)), int(np.sum(t9 == 1)), int(np.sum(t9 == 2))) == (3, 3, 3)

    t10 = thirds(np.array([10.0, 9.0, 8.0, 7.0, 6.0, 5.0, 4.0, 3.0, 2.0, 1.0]))
    assert np.array_equal(t10, np.array([2, 2, 2, 1, 1, 1, 0, 0, 0, 0], dtype=np.int8))
    assert (int(np.sum(t10 == 0)), int(np.sum(t10 == 1)), int(np.sum(t10 == 2))) == (4, 3, 3)

    t11 = thirds(np.array([11.0, 10.0, 9.0, 8.0, 7.0, 6.0, 5.0, 4.0, 3.0, 2.0, 1.0]))
    assert np.array_equal(t11, np.array([2, 2, 2, 1, 1, 1, 1, 0, 0, 0, 0], dtype=np.int8))
    assert (int(np.sum(t11 == 0)), int(np.sum(t11 == 1)), int(np.sum(t11 == 2))) == (4, 4, 3)

    # Equal widths crossing the borders: earlier seconds go to the lower third.
    t_tie = thirds(np.array([0.0, 5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 10.0, 10.0]))
    assert np.array_equal(t_tie, np.array([0, 0, 0, 1, 1, 1, 2, 2, 2], dtype=np.int8))

    # All widths equal.
    t_eq = thirds(np.ones(10, dtype=np.float64))
    assert np.array_equal(t_eq, np.array([0, 0, 0, 0, 1, 1, 1, 2, 2, 2], dtype=np.int8))

    for bad in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError, match="only finite numbers"):
            thirds(np.array([1.0, bad, 2.0]))


# ---------------------------------------------------------------------------
# 3. CELL
# ---------------------------------------------------------------------------


def test_cell_blocks_third_and_bounds() -> None:
    third_of = np.full(3 * DAY_S, 2, dtype=np.int8)
    s_055959 = BASE_S + 21_599
    s_060000 = BASE_S + 21_600
    d1_same = BASE_S + DAY_S + 100
    d1_other_third = BASE_S + DAY_S + 200
    d2_same = BASE_S + 2 * DAY_S + 21_599
    d2_other_third = BASE_S + 2 * DAY_S + 500

    third_of[s_055959 - BASE_S] = 0
    third_of[s_060000 - BASE_S] = 0
    third_of[d1_same - BASE_S] = 0
    third_of[d1_other_third - BASE_S] = 1
    third_of[d2_same - BASE_S] = 0
    third_of[d2_other_third - BASE_S] = 1

    c0 = cell(BASE_S, third_of, s_055959)
    assert c0.dtype == np.int64
    assert np.array_equal(c0, np.array([s_055959, d1_same, d2_same], dtype=np.int64))

    c1 = cell(BASE_S, third_of, s_060000)
    assert np.array_equal(c1, np.array([s_060000], dtype=np.int64))

    with pytest.raises(ValueError, match="is outside month"):
        cell(BASE_S, third_of, BASE_S - 1)
    with pytest.raises(ValueError, match="is outside month"):
        cell(BASE_S, third_of, BASE_S + 3 * DAY_S)


# ---------------------------------------------------------------------------
# 4. DRAWS
# ---------------------------------------------------------------------------


def test_draws_exact_and_single_element_cell() -> None:
    s = BASE_S + 12_345
    n = 500
    got = draws(68710, 3, s, n)
    expected = np.random.default_rng([68710, 3, s]).integers(0, n, size=400)
    assert got.dtype == np.int64
    assert got.shape == (400,)
    assert np.array_equal(got, expected)

    assert not np.array_equal(got, draws(68710, 4, s, n))
    assert not np.array_equal(got, draws(68710, 3, s + 1, n))

    # A cell of one second gives 400 zeros and therefore no twin.
    only_picks = draws(68710, 3, s, 1)
    assert np.all(only_picks == 0)
    tape = _make_tape(_filling_block_touch(s))
    ts = find_twins(
        _touch_parent(s),
        tape,
        EMPTY_FUNDING,
        np.array([s], dtype=np.int64),
        only_picks,
        lambda _u: STEP_CENT,
        BASE_MS + TEN_DAYS_MS,
    )
    assert ts.twins == ()
    assert ts.tried == 0


# ---------------------------------------------------------------------------
# 5. WHAT IS LEFT OUT
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_find_twins_exclusions_each_alone(is_buy: bool) -> None:
    s = BASE_S + 10_000
    ok_u = BASE_S + 30_000
    parent = _touch_parent(s, is_buy=is_buy)
    part_end_s = BASE_S + 100_000
    part_end_ms = part_end_s * 1_000

    def step_of(_u: int) -> int:
        return STEP_CENT

    # Duplicate second: picks [0, 0, 1] skip the repeat and continue to ok_u2.
    ok_u2 = BASE_S + 35_000
    rows = _filling_block_touch(ok_u) + _filling_block_touch(ok_u2)
    tape = _make_tape(rows, is_buy=is_buy, part_end_ms=part_end_ms)
    ts = find_twins(
        parent,
        tape,
        EMPTY_FUNDING,
        np.array([ok_u, ok_u2], dtype=np.int64),
        np.array([0, 0, 1]),
        step_of,
        part_end_ms,
    )
    assert [t.u for t in ts.twins] == [ok_u, ok_u2]
    assert ts.tried == 2

    # abs(u - s) <= 3600 (left out) vs 3601 (allowed), before and after s.
    # Each boundary second gets its own tape so adjacent blocks cannot interfere.
    for cand in (s + 3_600, s - 3_600):
        tape_no = _make_tape(_filling_block_touch(cand), is_buy=is_buy, part_end_ms=part_end_ms)
        ts_no = find_twins(
            parent,
            tape_no,
            EMPTY_FUNDING,
            np.array([cand], dtype=np.int64),
            np.array([0]),
            step_of,
            part_end_ms,
        )
        assert ts_no.twins == ()
        assert ts_no.tried == 0

        rows_next = sorted(_filling_block_touch(cand) + _filling_block_touch(ok_u))
        tape_next = _make_tape(rows_next, is_buy=is_buy, part_end_ms=part_end_ms)
        ts_next = find_twins(
            parent,
            tape_next,
            EMPTY_FUNDING,
            np.array([cand, ok_u], dtype=np.int64),
            np.array([0, 1]),
            step_of,
            part_end_ms,
        )
        assert [t.u for t in ts_next.twins] == [ok_u]
        assert ts_next.tried == 1

    for cand in (s + 3_601, s - 3_601):
        tape_ok = _make_tape(_filling_block_touch(cand), is_buy=is_buy, part_end_ms=part_end_ms)
        ts_ok = find_twins(
            parent,
            tape_ok,
            EMPTY_FUNDING,
            np.array([cand], dtype=np.int64),
            np.array([0]),
            step_of,
            part_end_ms,
        )
        assert [t.u for t in ts_ok.twins] == [cand]
        assert ts_ok.tried == 1

    # Part end cutoff: part_end_s - 3600 is left out, part_end_s - 3601 is allowed.
    # Each boundary second gets its own tape; ok_u verifies the next drawn pick is tried.
    u_last_ok = part_end_s - 3_601
    u_first_no = part_end_s - 3_600
    tape_e_no = _make_tape(_filling_block_touch(u_first_no), is_buy=is_buy, part_end_ms=part_end_ms)
    ts_e_no = find_twins(
        parent,
        tape_e_no,
        EMPTY_FUNDING,
        np.array([u_first_no], dtype=np.int64),
        np.array([0]),
        step_of,
        part_end_ms,
    )
    assert ts_e_no.twins == ()
    assert ts_e_no.tried == 0

    rows_e_next = sorted(_filling_block_touch(ok_u) + _filling_block_touch(u_first_no))
    tape_e_next = _make_tape(rows_e_next, is_buy=is_buy, part_end_ms=part_end_ms)
    ts_e_next = find_twins(
        parent,
        tape_e_next,
        EMPTY_FUNDING,
        np.array([u_first_no, ok_u], dtype=np.int64),
        np.array([0, 1]),
        step_of,
        part_end_ms,
    )
    assert [t.u for t in ts_e_next.twins] == [ok_u]
    assert ts_e_next.tried == 1

    tape_e_ok = _make_tape(_filling_block_touch(u_last_ok), is_buy=is_buy, part_end_ms=part_end_ms)
    ts_e_ok = find_twins(
        parent,
        tape_e_ok,
        EMPTY_FUNDING,
        np.array([u_last_ok], dtype=np.int64),
        np.array([0]),
        step_of,
        part_end_ms,
    )
    assert [t.u for t in ts_e_ok.twins] == [u_last_ok]
    assert ts_e_ok.tried == 1

    # Stale side: 10,001 ms old is left out, 10,000 ms old is allowed (both sides).
    for stale_ask in (True, False):
        u_stale = BASE_S + 20_000
        u_exact = BASE_S + 25_000
        rows_s: list[TradeRow] = [
            (u_stale * 1_000 - (10_001 if stale_ask else 100), 100.01, True, False),
            (u_stale * 1_000 - (100 if stale_ask else 10_001), 100.00, False, False),
            (u_stale * 1_000 + 1_000, 99.99, False, False),
            (u_stale * 1_000 + 2_500, 101.01, True, False),
            (u_exact * 1_000 - (10_000 if stale_ask else 100), 100.01, True, False),
            (u_exact * 1_000 - (100 if stale_ask else 10_000), 100.00, False, False),
            (u_exact * 1_000 + 1_000, 99.99, False, False),
            (u_exact * 1_000 + 2_500, 101.01, True, False),
        ]
        tape_s = _make_tape(sorted(rows_s), is_buy=is_buy, part_end_ms=part_end_ms)
        ts_s = find_twins(
            parent,
            tape_s,
            EMPTY_FUNDING,
            np.array([u_stale, u_exact], dtype=np.int64),
            np.array([0, 1]),
            step_of,
            part_end_ms,
        )
        assert [t.u for t in ts_s.twins] == [u_exact]
        assert ts_s.tried == 1

    # Gap row at cutoff (left out) vs cutoff - 1 (allowed).
    u_gap_in = BASE_S + 20_000
    u_gap_out = BASE_S + 25_000
    rows_g: list[TradeRow] = (
        [(u_gap_in * 1_000 - 10_000, 100.05, True, True)]
        + _filling_block_touch(u_gap_in)
        + [(u_gap_out * 1_000 - 10_001, 100.05, True, True)]
        + _filling_block_touch(u_gap_out)
    )
    tape_g = _make_tape(sorted(rows_g), is_buy=is_buy, part_end_ms=part_end_ms)
    ts_g = find_twins(
        parent,
        tape_g,
        EMPTY_FUNDING,
        np.array([u_gap_in, u_gap_out], dtype=np.int64),
        np.array([0, 1]),
        step_of,
        part_end_ms,
    )
    assert [t.u for t in ts_g.twins] == [u_gap_out]
    assert ts_g.tried == 1

    # b == a (left out) vs valid ok_u.
    u_eq = BASE_S + 20_000
    rows_eq: list[TradeRow] = [
        (u_eq * 1_000 - 200, 100.00, True, False),
        (u_eq * 1_000 - 100, 100.00, False, False),
        (u_eq * 1_000 + 1_000, 99.99, False, False),
        (u_eq * 1_000 + 2_500, 101.01, True, False),
    ] + _filling_block_touch(ok_u)
    tape_eq = _make_tape(sorted(rows_eq), is_buy=is_buy, part_end_ms=part_end_ms)
    ts_eq = find_twins(
        parent,
        tape_eq,
        EMPTY_FUNDING,
        np.array([u_eq, ok_u], dtype=np.int64),
        np.array([0, 1]),
        step_of,
        part_end_ms,
    )
    assert [t.u for t in ts_eq.twins] == [ok_u]
    assert ts_eq.tried == 1


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_find_twins_non_fills_count_as_tried_and_errors_rise(is_buy: bool) -> None:
    s = BASE_S + 10_000
    u_ref = BASE_S + 20_000
    u_gap = BASE_S + 21_000
    u_out = BASE_S + 22_000
    u_ok = BASE_S + 23_000
    part_end_ms = (BASE_S + 100_000) * 1_000
    rows: list[TradeRow] = [
        # Refused at A (price below order price before A).
        (u_ref * 1_000 - 200, 100.01, True, False),
        (u_ref * 1_000 - 100, 100.00, False, False),
        (u_ref * 1_000 + 500, 99.99, False, False),
        # Gap in [1000*u, A).
        (u_gap * 1_000 - 200, 100.01, True, False),
        (u_gap * 1_000 - 100, 100.00, False, False),
        (u_gap * 1_000 + 500, 100.00, False, True),
        # Ran out.
        (u_out * 1_000 - 200, 100.01, True, False),
        (u_out * 1_000 - 100, 100.00, False, False),
    ] + _filling_block_touch(u_ok)
    tape = _make_tape(sorted(rows), is_buy=is_buy, part_end_ms=part_end_ms)
    ts = find_twins(
        _touch_parent(s, is_buy=is_buy),
        tape,
        EMPTY_FUNDING,
        np.array([u_ref, u_gap, u_out, u_ok], dtype=np.int64),
        np.array([0, 1, 2, 3]),
        lambda _u: STEP_CENT,
        part_end_ms,
    )
    assert [t.u for t in ts.twins] == [u_ok]
    assert ts.tried == 4

    # Invalid Order levels (huge step rounds laid buy price or short target down to 0) must raise, not skip.
    laid_parent = (
        Parent(0, True, s, KIND_LAID, 900, 100.00, 104.00, 97.00, 104.00, 103.00)
        if is_buy
        else Parent(0, False, s, KIND_LAID, 900, 100.00, 96.00, 103.00, 96.00, 97.00)
    )
    tape_laid = _make_tape(_laid_posting_rows(u_ok, 51.50, is_buy=is_buy), is_buy=True, part_end_ms=part_end_ms)
    with pytest.raises(ValueError):
        find_twins(
            laid_parent,
            tape_laid,
            EMPTY_FUNDING,
            np.array([u_ok], dtype=np.int64),
            np.array([0]),
            lambda _u: 100 * E8_SCALE,
            part_end_ms,
        )

    # TapeShortError must propagate.
    short_tape = _make_tape(
        _filling_block_touch(u_ok)[:2],
        is_buy=is_buy,
        part_end_ms=part_end_ms,
        loaded_end_ms=u_ok * 1_000,
    )
    with pytest.raises(TapeShortError):
        find_twins(
            _touch_parent(s, is_buy=is_buy),
            short_tape,
            EMPTY_FUNDING,
            np.array([u_ok], dtype=np.int64),
            np.array([0]),
            lambda _u: STEP_CENT,
            part_end_ms,
        )


# ---------------------------------------------------------------------------
# 6. THE FIRST 20
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_find_twins_first_20_in_drawn_order_and_19_gives_nan(is_buy: bool) -> None:
    s = BASE_S + 1_000
    cell_s = np.array([BASE_S + 10_000 + i * 100 for i in range(25)], dtype=np.int64)
    rows: list[TradeRow] = []
    for u in cell_s:
        rows.extend(_filling_block_touch(int(u)))
    part_end_ms = (BASE_S + 100_000) * 1_000
    tape = _make_tape(sorted(rows), is_buy=is_buy, part_end_ms=part_end_ms)
    parent = _touch_parent(s, is_buy=is_buy)

    picks_25 = np.array(
        [24, 0, 23, 1, 22, 2, 21, 3, 20, 4, 19, 5, 18, 6, 17, 7, 16, 8, 15, 9, 14, 10, 13, 11, 12],
        dtype=np.int64,
    )
    ts_20 = find_twins(parent, tape, EMPTY_FUNDING, cell_s, picks_25, lambda _u: STEP_CENT, part_end_ms)
    assert len(ts_20.twins) == 20
    assert ts_20.tried == 20
    assert [t.u for t in ts_20.twins] == [int(cell_s[p]) for p in picks_25[:20]]

    ts_19 = find_twins(parent, tape, EMPTY_FUNDING, cell_s, picks_25[:19], lambda _u: STEP_CENT, part_end_ms)
    assert len(ts_19.twins) == 19
    assert ts_19.tried == 19
    assert math.isnan(excess(10.0, ts_19.twins))


# ---------------------------------------------------------------------------
# 7. LEVELS AT THE TOUCH
# ---------------------------------------------------------------------------


def test_twin_order_touch_levels_buy_and_mirror() -> None:
    u = BASE_S + 20_000
    buy_parent = _touch_parent(BASE_S + 1_000, is_buy=True)
    buy_tape = _make_tape(_posting_rows_touch(u, 50.01, is_buy=True), is_buy=True)

    o_b_cent = twin_order(buy_parent, buy_tape, u, STEP_CENT)
    assert o_b_cent == Order(True, u, 50.01, 60, 50.52, 49.75, None)

    o_b_nick = twin_order(buy_parent, buy_tape, u, STEP_NICKEL)
    assert o_b_nick == Order(True, u, 50.01, 60, 50.55, 49.75, None)

    # Sell mirror: E=100.00, target=99.00, stop=100.50, a=50.01.
    # 50.01 * 99/100 = 49.5099 -> down 49.50 (0.01 and 0.05).
    # 50.01 * 100.5/100 = 50.26005 -> up 50.27 (0.01) and 50.30 (0.05).
    sell_parent = _touch_parent(BASE_S + 1_000, is_buy=False)
    sell_tape = _make_tape(_posting_rows_touch(u, 50.01, is_buy=False), is_buy=True)

    o_s_cent = twin_order(sell_parent, sell_tape, u, STEP_CENT)
    assert o_s_cent == Order(False, u, 50.01, 60, 49.50, 50.27, None)

    o_s_nick = twin_order(sell_parent, sell_tape, u, STEP_NICKEL)
    assert o_s_nick == Order(False, u, 50.01, 60, 49.50, 50.30, None)


# ---------------------------------------------------------------------------
# 8. LEVELS OF A LAID ORDER
# ---------------------------------------------------------------------------


def test_twin_order_laid_exact_and_take_back() -> None:
    u = BASE_S + 20_000
    s = BASE_S + 1_000

    # Buy exact.
    p_buy = Parent(0, True, s, KIND_LAID, 900, 100.00, 104.00, 97.00, 104.00, 103.00)
    base_b = _laid_posting_rows(u, 51.50, is_buy=True)
    o_b = twin_order(p_buy, _make_tape(base_b), u, STEP_CENT)
    assert o_b == Order(True, u, 50.00, 900, 52.00, 48.50, 52.00)
    assert o_b is not None

    # Trade at 52.00 does not take it back; trade at 52.01 does.
    r_stay = rest(
        _make_tape(base_b + [(u * 1_000 + 100, 52.00, True, False), (u * 1_000 + 2_000, 49.99, False, False)]),
        o_b,
    )
    assert r_stay.kind == "filled"
    r_back = rest(
        _make_tape(base_b + [(u * 1_000 + 100, 52.01, True, False), (u * 1_000 + 2_000, 49.99, False, False)]),
        o_b,
    )
    assert r_back.kind == "taken_back"

    # Sell mirror exact.
    p_sell = Parent(0, False, s, KIND_LAID, 900, 100.00, 96.00, 103.00, 96.00, 97.00)
    base_s = _laid_posting_rows(u, 48.50, is_buy=False)
    o_s = twin_order(p_sell, _make_tape(base_s), u, STEP_CENT)
    assert o_s == Order(False, u, 50.00, 900, 48.00, 51.50, 48.00)
    assert o_s is not None

    r_s_stay = rest(
        _make_tape(base_s + [(u * 1_000 + 100, 48.00, False, False), (u * 1_000 + 2_000, 50.01, True, False)]),
        o_s,
    )
    assert r_s_stay.kind == "filled"
    r_s_back = rest(
        _make_tape(base_s + [(u * 1_000 + 100, 47.99, False, False), (u * 1_000 + 2_000, 50.01, True, False)]),
        o_s,
    )
    assert r_s_back.kind == "taken_back"


def test_twin_order_laid_non_terminating_fractions_and_float_flip() -> None:
    u = BASE_S + 20_000
    s = BASE_S + 1_000

    # Non-terminating buy (step 0.001):
    # own = 7 * 2.9 / 3 = 6.766666... -> down 6.766
    # target = 6.766 * 3.1 / 2.9 = 7.232620... -> up 7.233
    # stop = 6.766 * 2.8 / 2.9 = 6.532689... -> down 6.532
    # take_back = 7 * 3.2 / 3 = 7.466666... -> floor e8 7.46666666
    p_buy = Parent(0, True, s, KIND_LAID, 900, 2.900, 3.100, 2.800, 3.200, 3.000)
    o_b = twin_order(p_buy, _make_tape(_laid_posting_rows(u, 7.000, is_buy=True)), u, STEP_MIL)
    assert o_b == Order(True, u, 6.766, 900, 7.233, 6.532, 7.46666666)

    # Non-terminating sell mirror (step 0.001):
    # own = 7 * 3.1 / 3 = 7.233333... -> up 7.234
    # target = 7.234 * 2.9 / 3.1 = 6.767290... -> down 6.767
    # stop = 7.234 * 3.2 / 3.1 = 7.467354... -> up 7.468
    # take_back = 7 * 2.8 / 3 = 6.533333... -> ceil e8 6.53333334
    p_sell = Parent(0, False, s, KIND_LAID, 900, 3.100, 2.900, 3.200, 2.800, 3.000)
    o_s = twin_order(p_sell, _make_tape(_laid_posting_rows(u, 7.000, is_buy=False)), u, STEP_MIL)
    assert o_s == Order(False, u, 7.234, 900, 6.767, 7.468, 6.53333334)

    # Float product rounds to the other side of an exact step multiple.
    assert math.floor((100.0 * 0.29 / 1.0) * 100.0) / 100.0 == 28.99
    pf_buy = Parent(0, True, s, KIND_LAID, 900, 0.29, 0.30, 0.28, None, 1.00)
    of_b = twin_order(pf_buy, _make_tape(_laid_posting_rows(u, 100.00, is_buy=True)), u, STEP_CENT)
    assert of_b == Order(True, u, 29.00, 900, 30.00, 28.00, None)

    assert math.ceil((100.0 * 0.07 / 1.0) * 100.0) / 100.0 == 7.01
    pf_sell = Parent(0, False, s, KIND_LAID, 900, 0.07, 0.06, 0.08, None, 1.00)
    of_s = twin_order(pf_sell, _make_tape(_laid_posting_rows(u, 100.00, is_buy=False)), u, STEP_CENT)
    assert of_s == Order(False, u, 7.00, 900, 6.00, 8.00, None)


# ---------------------------------------------------------------------------
# 9. TAKING BACK ON THE FRACTION
# ---------------------------------------------------------------------------


def test_take_back_fraction_between_two_e8_units() -> None:
    u = BASE_S + 20_000
    s = BASE_S + 1_000

    # Buy: P(u)*HIGH/P(s) = 7 * 3.20 / 3.00 = 7.4666666666..., between 7.46666666 and 7.46666667.
    p_buy = Parent(0, True, s, KIND_LAID, 900, 2.90, 3.10, 2.80, 3.20, 3.00)
    base_b = _laid_posting_rows(u, 7.00, is_buy=True)
    o_b = twin_order(p_buy, _make_tape(base_b), u, STEP_CENT)
    assert o_b is not None
    assert o_b.take_back == 7.46666666
    r_b_no = rest(
        _make_tape(base_b + [(u * 1_000 + 100, 7.46666666, True, False), (u * 1_000 + 3_000, 6.75, False, False)]),
        o_b,
    )
    assert r_b_no.kind == "filled"
    r_b_yes = rest(
        _make_tape(base_b + [(u * 1_000 + 100, 7.46666667, True, False), (u * 1_000 + 3_000, 6.75, False, False)]),
        o_b,
    )
    assert r_b_yes.kind == "taken_back"

    # Sell: P(u)*LOW/P(s) = 7 * 2.80 / 3.00 = 6.5333333333..., between 6.53333333 and 6.53333334.
    p_sell = Parent(0, False, s, KIND_LAID, 900, 3.10, 2.90, 3.20, 2.80, 3.00)
    base_s = _laid_posting_rows(u, 7.00, is_buy=False)
    o_s = twin_order(p_sell, _make_tape(base_s), u, STEP_CENT)
    assert o_s is not None
    assert o_s.take_back == 6.53333334
    r_s_no = rest(
        _make_tape(base_s + [(u * 1_000 + 100, 6.53333334, False, False), (u * 1_000 + 3_000, 7.25, True, False)]),
        o_s,
    )
    assert r_s_no.kind == "filled"
    r_s_yes = rest(
        _make_tape(base_s + [(u * 1_000 + 100, 6.53333333, False, False), (u * 1_000 + 3_000, 7.25, True, False)]),
        o_s,
    )
    assert r_s_yes.kind == "taken_back"


# ---------------------------------------------------------------------------
# 10. A TWIN KEEPS NO ACCOUNT
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_twins_keep_no_account_overlapping_positions(is_buy: bool) -> None:
    s = BASE_S + 1_000
    u1 = BASE_S + 20_000
    u2 = u1 + 100
    rows: list[TradeRow] = [
        (u1 * 1_000 - 200, 100.01, True, False),
        (u1 * 1_000 - 100, 100.00, False, False),
        (u1 * 1_000 + 1_000, 99.99, False, False),  # F1
        (u2 * 1_000 - 200, 100.01, True, False),
        (u2 * 1_000 - 100, 100.00, False, False),
        (u2 * 1_000 + 1_000, 99.99, False, False),  # F2 before u1 exits
        (u1 * 1_000 + 500_000, 101.01, True, False),  # closes both positions
    ]
    part_end_ms = (BASE_S + 100_000) * 1_000
    tape = _make_tape(rows, is_buy=is_buy, part_end_ms=part_end_ms)
    ts = find_twins(
        _touch_parent(s, is_buy=is_buy),
        tape,
        EMPTY_FUNDING,
        np.array([u1, u2], dtype=np.int64),
        np.array([0, 1]),
        lambda _u: STEP_CENT,
        part_end_ms,
    )
    assert [t.u for t in ts.twins] == [u1, u2]
    assert ts.tried == 2
    assert ts.twins[1].fill_ms < ts.twins[0].end_ms


# ---------------------------------------------------------------------------
# 11. THREE SECONDS
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_find_twins_delay_three_seconds(is_buy: bool) -> None:
    s = BASE_S + 1_000
    u = BASE_S + 20_000
    part_end_ms = (BASE_S + 100_000) * 1_000
    f_ms = u * 1_000 + 3_000

    # Trade at +1500 does not fill; recovery at +2000 prevents refusal; trade at +3000 fills.
    # Stop touch at F+2999 does not trigger (delay 3000); recovery at F+2999 prevents stop_at_start.
    rows_target: list[TradeRow] = [
        (u * 1_000 - 200, 100.01, True, False),
        (u * 1_000 - 100, 100.00, False, False),
        (u * 1_000 + 1_500, 99.99, False, False),
        (u * 1_000 + 2_000, 100.00, False, False),
        (f_ms, 99.99, False, False),
        (f_ms + 2_999, 99.50, False, False),
        (f_ms + 2_999, 100.00, False, False),
        (f_ms + 5_000, 101.01, True, False),
    ]
    ts_t = find_twins(
        _touch_parent(s, is_buy=is_buy),
        _make_tape(rows_target, is_buy=is_buy, part_end_ms=part_end_ms),
        EMPTY_FUNDING,
        np.array([u], dtype=np.int64),
        np.array([0]),
        lambda _u: STEP_CENT,
        part_end_ms,
        delay_ms=3_000,
    )
    assert len(ts_t.twins) == 1
    assert ts_t.twins[0].fill_ms == f_ms
    assert ts_t.twins[0].end_kind == "target"
    assert ts_t.twins[0].end_ms == f_ms + 5_000

    # Stop touch at F+3000 does trigger, and crossing window remains 1000 ms.
    rows_stop = rows_target[:-1] + [
        (f_ms + 3_000, 99.50, False, False),
        (f_ms + 3_500, 99.60, False, False),
    ]
    ts_s = find_twins(
        _touch_parent(s, is_buy=is_buy),
        _make_tape(rows_stop, is_buy=is_buy, part_end_ms=part_end_ms),
        EMPTY_FUNDING,
        np.array([u], dtype=np.int64),
        np.array([0]),
        lambda _u: STEP_CENT,
        part_end_ms,
        delay_ms=3_000,
    )
    assert len(ts_s.twins) == 1
    assert ts_s.twins[0].fill_ms == f_ms
    assert ts_s.twins[0].end_kind == "stop"
    assert ts_s.twins[0].end_ms == f_ms + 4_000


# ---------------------------------------------------------------------------
# 12. THE SIXTH BP
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_twin_result_6_bp(is_buy: bool) -> None:
    s = BASE_S + 1_000
    u = BASE_S + 20_000
    part_end_ms = (BASE_S + 100_000) * 1_000
    parent = _touch_parent(s, is_buy=is_buy)

    # Crossing exit (stop).
    rows_stop: list[TradeRow] = [
        (u * 1_000 - 200, 100.01, True, False),
        (u * 1_000 - 100, 100.00, False, False),
        (u * 1_000 + 1_000, 99.99, False, False),
        (u * 1_000 + 2_500, 99.50, False, False),
        (u * 1_000 + 3_000, 99.50, False, False),
    ]
    ts_stop = find_twins(
        parent,
        _make_tape(rows_stop, is_buy=is_buy, part_end_ms=part_end_ms),
        EMPTY_FUNDING,
        np.array([u], dtype=np.int64),
        np.array([0]),
        lambda _u: STEP_CENT,
        part_end_ms,
    )
    tw_s = ts_stop.twins[0]
    assert not tw_s.resting
    if is_buy:
        assert math.isclose(tw_s.result_bp, -56.975, rel_tol=0.0, abs_tol=1e-12)
        assert math.isclose(tw_s.result_6_bp, -57.97, rel_tol=0.0, abs_tol=1e-12)
        assert math.isclose(tw_s.result_bp - tw_s.result_6_bp, 0.995, rel_tol=0.0, abs_tol=1e-12)
    else:
        assert math.isclose(tw_s.result_bp, -57.025, rel_tol=0.0, abs_tol=1e-12)
        assert math.isclose(tw_s.result_6_bp, -58.03, rel_tol=0.0, abs_tol=1e-12)
        assert math.isclose(tw_s.result_bp - tw_s.result_6_bp, 1.005, rel_tol=0.0, abs_tol=1e-12)

    # Resting exit (target).
    rows_target = _filling_block_touch(u)
    ts_target = find_twins(
        parent,
        _make_tape(rows_target, is_buy=is_buy, part_end_ms=part_end_ms),
        EMPTY_FUNDING,
        np.array([u], dtype=np.int64),
        np.array([0]),
        lambda _u: STEP_CENT,
        part_end_ms,
    )
    tw_t = ts_target.twins[0]
    assert tw_t.resting
    assert tw_t.result_bp == tw_t.result_6_bp
    expected_t = 95.98 if is_buy else 96.02
    assert math.isclose(tw_t.result_bp, expected_t, rel_tol=0.0, abs_tol=1e-12)


# ---------------------------------------------------------------------------
# 13. EXCESS
# ---------------------------------------------------------------------------


def test_excess_hand_fsum_and_counts() -> None:
    vals = [1e16, 1.0, -1e16, 2.0, -2.0, 0.5, 0.5] + [0.0] * 13
    twins = [Twin(BASE_S + i, 0, "target", 100.0, True, 0, 0.0, v, v) for i, v in enumerate(vals)]
    # A plain float loop drops 1.0 in (1e16 + 1.0) - 1e16 == 0.0, leaving 2.0 - 2.0 + 0.5 + 0.5 == 1.0.
    naive = 0.0
    for v in vals:
        naive += v
    assert naive == 1.0
    assert math.fsum(vals) == 2.0
    assert math.isclose(excess(1.6, twins), 1.5, rel_tol=0.0, abs_tol=1e-12)

    assert math.isnan(excess(1.6, twins[:19]))
    with pytest.raises(ValueError, match="at most 20 twins"):
        excess(1.6, twins + [twins[0]])


# ---------------------------------------------------------------------------
# 14. FILL FIGURES
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_fill_figures_thin_beyond_and_exit_fill(is_buy: bool) -> None:
    # Exact 1000.0 vs 999.99.
    for qty_fill, expected_val, expected_thin in (
        (10.0, 1_000.0, False),
        (9.9999, 999.99, True),
    ):
        order = Order(
            is_buy,
            BASE_S,
            100.01 if is_buy else 99.99,
            60,
            101.01 if is_buy else 98.99,
            99.51 if is_buy else 100.49,
        )
        rows: list[QtyRow] = [
            (BASE_MS - 200, 100.02, 1.0, True, False),
            (BASE_MS - 100, 100.01, 1.0, False, False),
            (BASE_MS + 1_000, 100.00, qty_fill, False, False),
            (BASE_MS + 2_500, 101.02, 2.0, True, False),
        ]
        tape, qty = _make_qty_tape(rows, is_buy=is_buy)
        r = rest(tape, order)
        ex = hold(tape, order, r, EMPTY_FUNDING)
        ff = fill_figures(tape, qty, order, r, ex)
        assert math.isclose(ff.fill_value, expected_val, rel_tol=0.0, abs_tol=1e-9)
        assert ff.thin_fill is expected_thin
        assert math.isclose(ff.beyond_value, expected_val, rel_tol=0.0, abs_tol=1e-9)
        assert ff.thin_beyond is expected_thin

    # Resting exit fill of exactly 1000.0 (False) vs 999.99 (True), with exit trade price 100.00 in both sides.
    for qty_ex, expected_ex_val, expected_ex_thin in (
        (10.0, 1_000.0, False),
        (9.9999, 999.99, True),
    ):
        order_ex = Order(
            is_buy,
            BASE_S,
            99.00 if is_buy else 101.00,
            60,
            99.99 if is_buy else 100.01,
            98.50 if is_buy else 101.50,
        )
        rows_ex: list[QtyRow] = [
            (BASE_MS - 200, 99.01, 1.0, True, False),
            (BASE_MS - 100, 99.00, 1.0, False, False),
            (BASE_MS + 1_000, 98.99, 10.0, False, False),
            (BASE_MS + 2_500, 100.00, qty_ex, True, False),
        ]
        tape_ex, qty_ex_arr = _make_qty_tape(rows_ex, is_buy=is_buy)
        r_ex = rest(tape_ex, order_ex)
        ex_ex = hold(tape_ex, order_ex, r_ex, EMPTY_FUNDING)
        ff_ex = fill_figures(tape_ex, qty_ex_arr, order_ex, r_ex, ex_ex)
        assert math.isclose(ff_ex.exit_fill_value, expected_ex_val, rel_tol=0.0, abs_tol=1e-9)
        assert ff_ex.thin_exit_fill is expected_ex_thin

    # Window inclusion/exclusion + exit trade selection (first trade at target skipped, gap skipped).
    order_w = Order(is_buy, BASE_S, 100.00, 60, 101.00 if is_buy else 99.00, 99.50 if is_buy else 100.50)
    rows_w: list[QtyRow] = [
        (BASE_MS - 200, 100.01, 1.0, True, False),
        (BASE_MS - 100, 100.00, 1.0, False, False),
        (BASE_MS + 1_000, 100.00, 5.0, False, False),  # at order price: excluded
        (BASE_MS + 1_000, 99.99, 5.0, True, False),  # wrong side: excluded
        (BASE_MS + 1_000, 99.99, 2.0, False, False),  # fill trade: 199.98
        (BASE_MS + 1_500, 99.98, 3.0, False, False),  # after fill, inside window: 299.94
        (BASE_MS + 2_500, 101.00, 9.0, True, False),  # at target: does not fill exit
        (BASE_MS + 2_500, 101.02, 7.0, True, True),  # gap row at end_ms: skipped
        (BASE_MS + 2_500, 101.01, 4.0, True, False),  # actual resting exit fill
        (BASE_MS + 61_000, 99.97, 1.0, False, False),  # at A + 1000*T: included (99.97)
        (BASE_MS + 61_001, 99.96, 50.0, False, False),  # after A + 1000*T: excluded
    ]
    tape_w, qty_w = _make_qty_tape(rows_w, is_buy=is_buy)
    r_w = rest(tape_w, order_w)
    ex_w = hold(tape_w, order_w, r_w, EMPTY_FUNDING)
    ff_w = fill_figures(tape_w, qty_w, order_w, r_w, ex_w)
    expected_beyond = 199.98 + 299.94 + 99.97 if is_buy else (100.01 * 2.0 + 100.02 * 3.0 + 100.03 * 1.0)
    assert math.isclose(ff_w.beyond_value, expected_beyond, rel_tol=0.0, abs_tol=1e-9)
    assert ff_w.thin_beyond is True
    expected_exit_val = 101.01 * 4.0 if is_buy else 98.99 * 4.0
    assert math.isclose(ff_w.exit_fill_value, expected_exit_val, rel_tol=0.0, abs_tol=1e-9)
    assert ff_w.thin_exit_fill is True

    # Crossing exit -> NaN exit_fill_value and thin_exit_fill False.
    rows_c: list[QtyRow] = [
        (BASE_MS - 200, 100.01, 1.0, True, False),
        (BASE_MS - 100, 100.00, 1.0, False, False),
        (BASE_MS + 1_000, 99.99, 2.0, False, False),
        (BASE_MS + 2_500, 99.50, 3.0, False, False),
        (BASE_MS + 3_000, 99.50, 1.0, False, False),
    ]
    tape_c, qty_c = _make_qty_tape(rows_c, is_buy=is_buy)
    r_c = rest(tape_c, order_w)
    ex_c = hold(tape_c, order_w, r_c, EMPTY_FUNDING)
    ff_c = fill_figures(tape_c, qty_c, order_w, r_c, ex_c)
    assert math.isnan(ff_c.exit_fill_value)
    assert ff_c.thin_exit_fill is False

    # Missing resting-exit fill raises ValueError.
    missing_exit = type(ex_w)("target", 101.00 if is_buy else 99.00, True, BASE_MS + 9_999, 0.0, 0.0, None)
    with pytest.raises(ValueError, match="No filling trade found"):
        fill_figures(tape_c, qty_c, order_w, r_c, missing_exit)


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_fill_figures_float_sum_under_1000_exact_is_not_thin(is_buy: bool) -> None:
    if is_buy:
        order = Order(True, BASE_S, 20.00, 60, 22.00, 13.00)
        rows: list[QtyRow] = [
            (BASE_MS - 200, 20.01, 1.0, True, False),
            (BASE_MS - 100, 20.00, 1.0, False, False),
            (BASE_MS + 1_000, 0.29, 3_400.0, False, False),
            (BASE_MS + 1_100, 14.00, 1.0, False, False),
            (BASE_MS + 2_500, 22.01, 1.0, True, False),
        ]
    else:
        order = Order(False, BASE_S, 0.20, 60, 0.15, 15.00)
        rows = [
            (BASE_MS - 200, 0.19, 1.0, False, False),
            (BASE_MS - 100, 0.20, 1.0, True, False),
            (BASE_MS + 1_000, 0.29, 3_400.0, True, False),
            (BASE_MS + 1_100, 14.00, 1.0, True, False),
            (BASE_MS + 2_500, 0.14, 1.0, False, False),
        ]
    tape, qty = _make_qty_tape(rows, is_buy=True)
    r = rest(tape, order)
    ex = hold(tape, order, r, EMPTY_FUNDING)
    ff = fill_figures(tape, qty, order, r, ex)
    assert ff.beyond_value == 999.9999999999999
    assert ff.thin_beyond is False


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_fill_figures_deep_later_and_same_ms(is_buy: bool) -> None:
    order = Order(is_buy, BASE_S, 100.00, 60, 101.00 if is_buy else 99.00, 99.50 if is_buy else 100.50)

    # Exact 0.92 * E (mirror 1.08 * E) at end_ms counts; one step above (below) does not.
    for deep_px, exp_later in ((92.00, True), (92.00000001, False)):
        rows: list[QtyRow] = [
            (BASE_MS - 200, 100.01, 1.0, True, False),
            (BASE_MS - 100, 100.00, 1.0, False, False),
            (BASE_MS + 1_000, 99.99, 1.0, False, False),
            (BASE_MS + 2_500, deep_px, 1.0, False, False),
        ]
        tape, qty = _make_qty_tape(rows, is_buy=is_buy)
        r = rest(tape, order)
        ex = hold(tape, order, r, EMPTY_FUNDING)
        ff = fill_figures(tape, qty, order, r, ex)
        assert ff.deep_later_ms is exp_later
        assert ff.deep_same_ms is False

    # Trade behind the fill in the same ms sets only deep_same_ms.
    rows_same: list[QtyRow] = [
        (BASE_MS - 200, 100.01, 1.0, True, False),
        (BASE_MS - 100, 100.00, 1.0, False, False),
        (BASE_MS + 1_000, 99.99, 1.0, False, False),
        (BASE_MS + 1_000, 92.00, 1.0, False, False),
        (BASE_MS + 1_500, 100.00, 1.0, False, False),
        (BASE_MS + 2_500, 101.01, 1.0, True, False),
    ]
    tape_s, qty_s = _make_qty_tape(rows_same, is_buy=is_buy)
    r_s = rest(tape_s, order)
    ex_s = hold(tape_s, order, r_s, EMPTY_FUNDING)
    ff_s = fill_figures(tape_s, qty_s, order, r_s, ex_s)
    assert ff_s.deep_same_ms is True
    assert ff_s.deep_later_ms is False

    # The filling trade itself at 0.92 * E sets neither flag.
    rows_self: list[QtyRow] = [
        (BASE_MS - 200, 100.01, 1.0, True, False),
        (BASE_MS - 100, 100.00, 1.0, False, False),
        (BASE_MS + 1_000, 92.00, 1.0, False, False),
        (BASE_MS + 1_500, 100.00, 1.0, False, False),
        (BASE_MS + 2_500, 101.01, 1.0, True, False),
    ]
    tape_self, qty_self = _make_qty_tape(rows_self, is_buy=is_buy)
    r_self = rest(tape_self, order)
    ex_self = hold(tape_self, order, r_self, EMPTY_FUNDING)
    ff_self = fill_figures(tape_self, qty_self, order, r_self, ex_self)
    assert ff_self.deep_same_ms is False
    assert ff_self.deep_later_ms is False


# ---------------------------------------------------------------------------
# 15. AGAINST posting_valid
# ---------------------------------------------------------------------------


def test_posting_on_tape_matches_posting_valid_2000_seconds() -> None:
    rng = np.random.default_rng(68711)
    jumps = [200, 500, 1_000, 1_500, 9_999, 10_000, 10_001, 15_000]
    jump_probs = [0.25, 0.25, 0.20, 0.20, 0.025, 0.025, 0.025, 0.025]
    rows: list[TradeRow] = []
    t = BASE_MS - 20_000
    while t < BASE_MS + 2_200_000:
        jump = int(rng.choice(jumps, p=jump_probs))
        t += jump
        px = float(np.round(rng.uniform(99.95, 100.05), 2))
        bc = bool(rng.integers(0, 2))
        is_gap = bool(rng.random() < 0.02)
        rows.append((t, px, bc, is_gap))

    day = list(
        days_from_chunks([_rows_to_chunk(rows)], symbol="TEST", warm_start_ms=BASE_MS - DAY_MS, end_ms=BASE_MS + DAY_MS)
    )[1]
    tape = _make_tape(rows, part_end_ms=BASE_MS + DAY_MS)

    n_valid = 0
    n_invalid = 0
    for s in range(BASE_S + 100, BASE_S + 2_100):
        got = posting_on_tape(tape, s)
        want = posting_valid(day, s)
        assert (got is not None) == want, f"mismatch at s={s}: got={got}, want={want}"
        if got is not None:
            n_valid += 1
            j = s - day.base_s - 1
            assert got == (float(day.last_sell_price[j]), float(day.last_buy_price[j]))
        else:
            n_invalid += 1
    assert n_valid >= 100
    assert n_invalid >= 100


# ---------------------------------------------------------------------------
# 16. THE SLOW SECOND WAY
# ---------------------------------------------------------------------------


def _slow_round_frac_step(val: Fraction, step_e8: int, *, up: bool) -> float:
    num = val.numerator * E8_SCALE
    den = val.denominator * step_e8
    q = -((-num) // den) if up else (num // den)
    return float(Fraction(q * step_e8, E8_SCALE))


def _slow_order(parent: Parent, tape: Tape, u: int, step_e8: int) -> Order | None:
    t_post = u * 1_000
    cutoff = t_post - 10_000
    b_val: float | None = None
    a_val: float | None = None
    p_u: float | None = None
    lo = tape.left_bound(cutoff)
    hi = tape.left_bound(t_post)
    if lo >= hi:
        return None
    for idx in range(lo, hi):
        if bool(tape.gap[idx]):
            return None
        px = float(tape.price[idx])
        p_u = px
        if bool(tape.buyer_crossed[idx]):
            a_val = px
        else:
            b_val = px
    if b_val is None or a_val is None or p_u is None or not (b_val < a_val):
        return None

    e_f = Fraction(price_to_e8(parent.price), E8_SCALE)
    t_f = Fraction(price_to_e8(parent.target), E8_SCALE)
    st_f = Fraction(price_to_e8(parent.stop), E8_SCALE)
    ps_f = Fraction(price_to_e8(parent.p_s), E8_SCALE)
    pu_f = Fraction(price_to_e8(p_u), E8_SCALE)

    if parent.kind == KIND_TOUCH:
        own_px = b_val if parent.is_buy else a_val
        own_f = Fraction(price_to_e8(own_px), E8_SCALE)
    else:
        own_px = _slow_round_frac_step(pu_f * e_f / ps_f, step_e8, up=not parent.is_buy)
        own_f = Fraction(price_to_e8(own_px), E8_SCALE)

    target_px = _slow_round_frac_step(own_f * t_f / e_f, step_e8, up=parent.is_buy)
    stop_px = _slow_round_frac_step(own_f * st_f / e_f, step_e8, up=not parent.is_buy)

    tb_px: float | None = None
    if parent.take_back is not None:
        tb_f = pu_f * Fraction(price_to_e8(parent.take_back), E8_SCALE) / ps_f
        scaled = tb_f * E8_SCALE
        if not parent.is_buy:
            tb_e8 = -((-scaled.numerator) // scaled.denominator)
        else:
            tb_e8 = scaled.numerator // scaled.denominator
        tb_px = float(Fraction(tb_e8, E8_SCALE))

    return Order(parent.is_buy, u, own_px, parent.rest_s, target_px, stop_px, tb_px)


def test_find_twins_30_trades_slow_second_way(capsys: pytest.CaptureFixture[str]) -> None:
    n_days = 28
    month_s = n_days * DAY_S
    part_end_s = BASE_S + month_s
    part_end_ms = part_end_s * 1_000

    # Dense month built with numpy: one sell (+500 ms) and one buy (+600 ms) every 4 s across
    # [BASE_S - 3600, part_end_s), so both sides appear within 5 s at all hours and every integer second
    # has a valid posting with b < a.
    step_s = 4
    n_steps = month_s // step_s
    step_off_s = np.arange(-(HOUR_S // step_s), n_steps, dtype=np.int64) * step_s
    step_sec = BASE_S + step_off_s
    step_hour = step_off_s // HOUR_S
    step_day = step_off_s // DAY_S

    # Three distinct hour amplitudes in 2-hour blocks so trailing 1-hour windows visit pure width levels.
    # A 48 s sine wave swings >= 1.60 peak-to-trough within 24 s (above laid distance, target, and stop).
    hour_amps = np.array([0.80, 1.50, 2.50], dtype=np.float64)
    amp = hour_amps[(step_hour // 2) % 3]
    day_off = 0.05 * ((step_day % 5) - 2).astype(np.float64)
    mid = np.round(100.0 + day_off + amp * np.sin((2.0 * math.pi / 48.0) * step_off_s), 2)
    bid = np.round(mid - 0.02, 2)
    ask = np.round(mid + 0.02, 2)

    n_trades = 2 * step_sec.shape[0]
    rt = np.empty(n_trades, dtype=np.int64)
    rt[0::2] = step_sec * 1_000 + 500
    rt[1::2] = step_sec * 1_000 + 600
    price = np.empty(n_trades, dtype=np.float64)
    price[0::2] = bid
    price[1::2] = ask
    buyer_crossed = np.zeros(n_trades, dtype=np.bool_)
    buyer_crossed[1::2] = True
    gap = np.zeros(n_trades, dtype=np.bool_)
    tape = Tape(
        rt=rt,
        price=price,
        buyer_crossed=buyer_crossed,
        gap=gap,
        loaded_end_ms=part_end_ms,
        part_end_ms=part_end_ms,
    )

    # Daily step differs by day parity to exercise step_of(u).
    def step_of(u: int) -> int:
        day_idx = (u - BASE_S) // DAY_S
        return STEP_CENT if day_idx % 2 == 0 else 500_000

    # Compute hourly widths across the 28 days using hour_widths on minimal Days.
    all_high = np.full(month_s + HOUR_S, math.nan, dtype=np.float64)
    all_low = np.full(month_s + HOUR_S, math.nan, dtype=np.float64)
    sec_idx = step_off_s + HOUR_S
    all_high[sec_idx] = ask
    all_low[sec_idx] = bid

    width_chunks: list[np.ndarray] = []
    for d in range(n_days):
        d_high = np.full(TOTAL_S, math.nan, dtype=np.float64)
        d_low = np.full(TOTAL_S, math.nan, dtype=np.float64)
        src_lo = d * DAY_S
        src_hi = src_lo + DAY_S + HOUR_S
        d_high[PREFIX_S - HOUR_S :] = all_high[src_lo:src_hi]
        d_low[PREFIX_S - HOUR_S :] = all_low[src_lo:src_hi]
        width_chunks.append(hour_widths(_make_empty_day(BASE_S + d * DAY_S, d_high, d_low)))
    widths = np.concatenate(width_chunks)

    third_fast = thirds(widths)
    # Slow independent sort using Python's stable sorted().
    widths_list = widths.tolist()
    slow_order = sorted(range(month_s), key=widths_list.__getitem__)
    q, r_mod = divmod(month_s, 3)
    cut1 = q + (1 if r_mod > 0 else 0)
    cut2 = cut1 + q + (1 if r_mod > 1 else 0)
    slow_order_arr = np.asarray(slow_order, dtype=np.int64)
    third_slow = np.empty(month_s, dtype=np.int8)
    third_slow[slow_order_arr[:cut1]] = 0
    third_slow[slow_order_arr[cut1:cut2]] = 1
    third_slow[slow_order_arr[cut2:]] = 2
    assert np.array_equal(third_fast, third_slow)

    all_secs = BASE_S + np.arange(month_s, dtype=np.int64)
    all_hour_block = ((all_secs % DAY_S) // HOUR_S) // 6

    funding_times = np.array([BASE_MS + (d * 28_800 + 14_400) * 1_000 for d in range(n_days * 3)], dtype=np.int64)
    funding_rates = np.full(len(funding_times), 0.0001, dtype=np.float64)
    funding = FundingHistory(times_ms=funding_times, rates=funding_rates)

    # 30 parent trades spanning touch/laid (with and without take_back), both sides, all blocks and thirds.
    trades_with_20 = 0
    seen_end_kinds: set[str] = set()
    any_non_fill = False
    for i in range(30):
        day_idx = i % 20
        blk = i % 4
        in_blk_s = (i % 6) * HOUR_S + 1_800
        s = BASE_S + day_idx * DAY_S + blk * 21_600 + in_blk_s
        is_buy = (i % 2) == 0
        kind = KIND_TOUCH if (i % 3 == 0) else KIND_LAID
        p_s = 100.00
        if is_buy:
            tb = 101.20 if (kind == KIND_LAID and i % 4 == 0) else None
            if kind == KIND_TOUCH:
                parent = Parent(i % 10, True, s, kind, 60, 100.00, 101.00, 99.50, None, p_s)
            else:
                parent = Parent(i % 10, True, s, kind, 900, 99.50, 101.00, 98.50, tb, p_s)
        else:
            tb = 98.80 if (kind == KIND_LAID and i % 4 == 1) else None
            if kind == KIND_TOUCH:
                parent = Parent(i % 10, False, s, kind, 60, 100.00, 99.00, 100.50, None, p_s)
            else:
                parent = Parent(i % 10, False, s, kind, 900, 100.50, 99.00, 101.50, tb, p_s)

        cell_s = cell(BASE_S, third_fast, s)
        s_idx = s - BASE_S
        cell_slow = all_secs[(all_hour_block == int(all_hour_block[s_idx])) & (third_slow == int(third_slow[s_idx]))]
        assert np.array_equal(cell_s, cell_slow)

        picks = draws(68712, parent.coin_idx, s, len(cell_s))
        got = find_twins(parent, tape, funding, cell_s, picks, step_of, part_end_ms)

        # Slow independent loop over picks.
        seen_s: set[int] = set()
        slow_twins: list[Twin] = []
        slow_tried = 0
        for p in picks:
            u = int(cell_slow[int(p)])
            if u in seen_s:
                continue
            seen_s.add(u)
            if abs(u - s) <= HOUR_S:
                continue
            if not (u < part_end_ms / 1_000.0 - 3_600.0):
                continue
            ord_s = _slow_order(parent, tape, u, step_of(u))
            if ord_s is None:
                continue
            slow_tried += 1
            r_s = rest(tape, ord_s, delay_ms=1_000)
            if r_s.kind != "filled":
                continue
            ex_s = hold(tape, ord_s, r_s, funding, mu=None, delay_ms=1_000)
            res_6 = result_bp(ord_s.is_buy, ord_s.price, ex_s.price, ex_s.resting, ex_s.funding_bp, cross_fee_bp=6.0)
            slow_twins.append(
                Twin(
                    u,
                    r_s.end_ms,
                    ex_s.kind,
                    ex_s.price,
                    ex_s.resting,
                    ex_s.end_ms,
                    ex_s.funding_bp,
                    ex_s.result_bp,
                    res_6,
                )
            )
            if len(slow_twins) == 20:
                break

        assert got.tried == slow_tried
        assert got.twins == tuple(slow_twins)
        ex_got = excess(5.0, got.twins)
        ex_want = excess(5.0, slow_twins)
        if math.isnan(ex_want):
            assert math.isnan(ex_got)
        else:
            assert ex_got == ex_want

        if len(got.twins) == 20:
            trades_with_20 += 1
        for tw in got.twins:
            seen_end_kinds.add(tw.end_kind)
        if got.tried > len(got.twins):
            any_non_fill = True

    with capsys.disabled():
        print(f"\nTRADES_WITH_20_TWINS {trades_with_20} of 30")
    assert trades_with_20 >= 10
    assert "target" in seen_end_kinds
    assert "stop" in seen_end_kinds
    assert any_non_fill


def test_malformed_input_is_refused_by_its_own_guard() -> None:
    s = BASE_S + 10_000
    u = BASE_S + 20_000
    part_end_ms = (BASE_S + 100_000) * 1_000
    parent = _touch_parent(s)
    tape_one = _make_tape(_filling_block_touch(u), part_end_ms=part_end_ms)
    cell_one = np.array([u], dtype=np.int64)

    with pytest.raises(ValueError, match="n must be positive"):
        draws(68736, 0, s, 0)
    with pytest.raises(ValueError, match="must be non-negative"):
        draws(-1, 0, s, 10)

    for bad_pick in (1, -1):
        with pytest.raises(IndexError, match="out of bounds"):
            find_twins(
                parent,
                tape_one,
                EMPTY_FUNDING,
                cell_one,
                np.array([bad_pick], dtype=np.int64),
                lambda _u: STEP_CENT,
                part_end_ms,
            )

    with pytest.raises(ValueError, match="step_e8 must be positive"):
        find_twins(
            parent,
            tape_one,
            EMPTY_FUNDING,
            cell_one,
            np.array([0], dtype=np.int64),
            lambda _u: 0,
            part_end_ms,
        )

    with pytest.raises(ValueError, match="Long parent levels"):
        Parent(0, True, s, KIND_TOUCH, 60, 100.0, 99.0, 98.0, None, 100.0)
    with pytest.raises(ValueError, match="Short parent levels"):
        Parent(0, False, s, KIND_TOUCH, 60, 100.0, 101.0, 102.0, None, 100.0)

    order = Order(True, BASE_S, 100.00, 60, 101.00, 99.50)
    rows: list[QtyRow] = [
        (BASE_MS - 200, 100.01, 1.0, True, False),
        (BASE_MS - 100, 100.00, 1.0, False, False),
        (BASE_MS + 1_000, 99.99, 2.0, False, False),
        (BASE_MS + 2_500, 101.01, 2.0, True, False),
    ]
    tape_q, qty = _make_qty_tape(rows)
    r_ok = rest(tape_q, order)
    ex_ok = hold(tape_q, order, r_ok, EMPTY_FUNDING)

    with pytest.raises(ValueError, match="does not match tape length"):
        fill_figures(tape_q, qty[:-1], order, r_ok, ex_ok)
    with pytest.raises(ValueError, match="requires a filled Rest"):
        fill_figures(tape_q, qty, order, Rest(kind="ran_out", end_ms=BASE_MS + 61_000, index=-1), ex_ok)
    with pytest.raises(ValueError, match="does not match tape.rt"):
        fill_figures(tape_q, qty, order, Rest(kind="filled", end_ms=r_ok.end_ms + 1, index=r_ok.index), ex_ok)

    short_high = np.full(TOTAL_S - 1, math.nan, dtype=np.float64)
    full_low = np.full(TOTAL_S, math.nan, dtype=np.float64)
    with pytest.raises(ValueError, match="Expected day high/low length"):
        hour_widths(_make_empty_day(BASE_S, short_high, full_low))
