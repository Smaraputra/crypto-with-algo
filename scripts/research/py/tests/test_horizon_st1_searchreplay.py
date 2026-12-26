"""Tests for horizon.st1.searchreplay (draft 12 exact rules of the search)."""

import math
from collections import Counter

import numpy as np
import pytest

from horizon.st1 import searchreplay
from horizon.st1.searchreplay import (
    Order,
    Rest,
    Tape,
    TapeShortError,
    funding_bp,
    hold,
    month_mu,
    rest,
    result_bp,
)
from horizon.st1.searchsignals import FundingHistory

TEN_DAYS_MS = 10 * 86_400_000
EMPTY_FUNDING = FundingHistory(times_ms=np.array([], dtype=np.int64), rates=np.array([], dtype=np.float64))
BASE_TRADES_LONG = [(-500, 100.02, True, False), (-300, 100.00, False, False)]
FILL_LONG = (1_500, 99.99, False, False)
H_MS = 1_500 + 3_600_000  # 3,601,500
THREE_D_MS = 1_500 + 259_200_000  # 259,201,500

REST_KINDS = ("filled", "refused", "taken_back", "gap", "ran_out")
EXIT_KINDS = ("target", "stop", "stop_at_start", "rest_60", "refused_60", "ran_out_60", "three_days", "part_end")
FREE_OFFSETS = (-1_001, -1_000, -1, 0, 1, 500, 999, 1_000, 1_001, 2_000)

TradeRow = tuple[int, float, bool, bool]


def _mirror_trades(rows: list[TradeRow]) -> list[TradeRow]:
    """Mirror a long-side trade list: `p -> 200 - p`, swap buyer/seller crossing, keep gap flag."""
    return [(t, 200.0 - p, not bc, g) for t, p, bc, g in rows]


def _make_tape(
    rows: list[TradeRow],
    *,
    is_buy: bool = True,
    part_end_ms: int = TEN_DAYS_MS,
    loaded_end_ms: int | None = None,
) -> Tape:
    use_rows = rows if is_buy else _mirror_trades(rows)
    if loaded_end_ms is None:
        loaded_end_ms = part_end_ms
    if not use_rows:
        return Tape(
            rt=np.array([], dtype=np.int64),
            price=np.array([], dtype=np.float64),
            buyer_crossed=np.array([], dtype=np.bool_),
            gap=np.array([], dtype=np.bool_),
            loaded_end_ms=loaded_end_ms,
            part_end_ms=part_end_ms,
        )
    return Tape(
        rt=np.array([r[0] for r in use_rows], dtype=np.int64),
        price=np.array([r[1] for r in use_rows], dtype=np.float64),
        buyer_crossed=np.array([r[2] for r in use_rows], dtype=np.bool_),
        gap=np.array([r[3] for r in use_rows], dtype=np.bool_),
        loaded_end_ms=loaded_end_ms,
        part_end_ms=part_end_ms,
    )


def _touch_order(*, is_buy: bool = True) -> Order:
    if is_buy:
        return Order(is_buy=True, s=0, price=100.00, rest_s=60, target=101.00, stop=99.50, take_back=None)
    return Order(is_buy=False, s=0, price=100.00, rest_s=60, target=99.00, stop=100.50, take_back=None)


def _laid_order(*, is_buy: bool = True) -> Order:
    if is_buy:
        return Order(is_buy=True, s=0, price=99.00, rest_s=900, target=101.00, stop=98.00, take_back=101.00)
    return Order(is_buy=False, s=0, price=101.00, rest_s=900, target=99.00, stop=102.00, take_back=99.00)


def _assert_exit(
    ex,
    *,
    kind: str,
    price: float,
    end_ms: int,
    expected_bp: float,
    resting: bool,
    ahead: bool | None,
) -> None:
    assert ex.kind == kind
    assert math.isclose(ex.price, price, rel_tol=0.0, abs_tol=1e-9), f"price {ex.price} != {price}"
    assert ex.end_ms == end_ms
    assert ex.resting is resting
    assert ex.ahead is ahead
    assert math.isclose(ex.result_bp, expected_bp, rel_tol=0.0, abs_tol=1e-4), (
        f"result_bp {ex.result_bp:.6f} != {expected_bp:.6f}"
    )


# ---------------------------------------------------------------------------
# A. The order (table cases A1 to A19, each on both long and mirror)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_order_cases_a1_to_a19(is_buy: bool) -> None:
    touch = _touch_order(is_buy=is_buy)
    laid = _laid_order(is_buy=is_buy)

    cases: list[tuple[str, Order, list[TradeRow], int, str, int]] = [
        ("A1", touch, BASE_TRADES_LONG + [(1_000, 99.99, False, False)], 1_000, "filled", 1_000),
        ("A2", touch, BASE_TRADES_LONG + [(999, 99.99, False, False)], 1_000, "refused", 1_000),
        ("A3", touch, BASE_TRADES_LONG + [(900, 100.00, True, False), FILL_LONG], 1_000, "refused", 1_000),
        ("A4", touch, BASE_TRADES_LONG + [(900, 100.00, False, False), FILL_LONG], 1_000, "filled", 1_500),
        ("A5", touch, BASE_TRADES_LONG + [(61_000, 99.99, False, False)], 1_000, "filled", 61_000),
        ("A6", touch, BASE_TRADES_LONG + [(61_001, 99.99, False, False)], 1_000, "ran_out", 61_000),
        (
            "A7",
            touch,
            BASE_TRADES_LONG + [(5_000, 100.00, False, False), (6_000, 99.99, True, False)],
            1_000,
            "ran_out",
            61_000,
        ),
        ("A8", touch, BASE_TRADES_LONG + [(500, 100.01, True, True), FILL_LONG], 1_000, "gap", 500),
        ("A9", touch, BASE_TRADES_LONG + [(700, 99.99, False, True)], 1_000, "gap", 700),
        (
            "A10",
            touch,
            BASE_TRADES_LONG + [(5_000, 99.99, False, True), (6_000, 99.98, False, False)],
            1_000,
            "gap",
            5_000,
        ),
        (
            "A11",
            touch,
            BASE_TRADES_LONG + [FILL_LONG, (61_001, 100.00, False, True)],
            1_000,
            "filled",
            1_500,
        ),
        (
            "A12",
            laid,
            BASE_TRADES_LONG + [(200, 101.01, True, False), (1_999, 98.99, False, False)],
            1_000,
            "filled",
            1_999,
        ),
        (
            "A13",
            laid,
            BASE_TRADES_LONG + [(200, 101.01, True, False), (2_000, 98.99, False, False)],
            1_000,
            "taken_back",
            2_000,
        ),
        (
            "A14",
            laid,
            BASE_TRADES_LONG + [(1_000, 101.01, True, False), (2_500, 98.99, False, False)],
            1_000,
            "filled",
            2_500,
        ),
        (
            "A15",
            laid,
            BASE_TRADES_LONG + [(200, 101.00, True, False), (2_500, 98.99, False, False)],
            1_000,
            "filled",
            2_500,
        ),
        (
            "A16",
            laid,
            BASE_TRADES_LONG + [(899_500, 101.01, True, False), (900_900, 98.99, False, False)],
            1_000,
            "filled",
            900_900,
        ),
        (
            "A17",
            laid,
            BASE_TRADES_LONG + [(899_500, 101.01, True, False), (901_000, 98.99, False, False)],
            1_000,
            "taken_back",
            901_000,
        ),
        ("A18", touch, BASE_TRADES_LONG + [(1_000, 99.99, False, False)], 3_000, "refused", 3_000),
        (
            "A19",
            laid,
            BASE_TRADES_LONG + [(200, 101.01, True, False), (3_999, 98.99, False, False)],
            3_000,
            "filled",
            3_999,
        ),
    ]

    for label, order, rows, d_ms, exp_kind, exp_end in cases:
        tape = _make_tape(rows, is_buy=is_buy)
        got = rest(tape, order, delay_ms=d_ms)
        assert got.kind == exp_kind, f"{label} ({'buy' if is_buy else 'sell'}): {got}"
        assert got.end_ms == exp_end, f"{label} ({'buy' if is_buy else 'sell'}): {got}"
        if exp_kind == "filled":
            if label == "A11":
                assert got.index == 2
            else:
                assert got.index == len(rows) - 1
        else:
            assert got.index == -1

    # Take-back at the exact end of the resting order (901,000) beats ran_out even without a later fill trade.
    tb_tie_tape = _make_tape(BASE_TRADES_LONG + [(899_500, 101.01, True, False)], is_buy=is_buy)
    tb_tie = rest(tb_tie_tape, laid)
    assert tb_tie == Rest(kind="taken_back", end_ms=901_000, index=-1)


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_order_gap_boundary_cases(is_buy: bool) -> None:
    touch = _touch_order(is_buy=is_buy)

    # Gap row at exact active_ms (1,000) before fill at 1,500 -> gap at 1,000.
    t_gap_a = _make_tape(BASE_TRADES_LONG + [(1_000, 100.01, True, True), FILL_LONG], is_buy=is_buy)
    assert rest(t_gap_a, touch) == Rest(kind="gap", end_ms=1_000, index=-1)

    # Same with (900, 99.99 S) before it -> refused at 1,000 (rule 7 precedes trades at 1,000).
    t_ref_a = _make_tape(
        BASE_TRADES_LONG + [(900, 99.99, False, False), (1_000, 100.01, True, True), FILL_LONG],
        is_buy=is_buy,
    )
    assert rest(t_ref_a, touch) == Rest(kind="refused", end_ms=1_000, index=-1)

    # Gap row at exact order end (61,000) -> gap at 61,000, not filled.
    t_gap_end = _make_tape(BASE_TRADES_LONG + [(61_000, 99.99, False, True)], is_buy=is_buy)
    assert rest(t_gap_end, touch) == Rest(kind="gap", end_ms=61_000, index=-1)


# ---------------------------------------------------------------------------
# B. The position (table cases B1 to B20, each on both long and mirror)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_position_cases_b1_to_b20(is_buy: bool) -> None:
    order = _touch_order(is_buy=is_buy)

    cases: list[tuple[str, list[TradeRow], int, str, float, int, float, float, bool, bool | None]] = [
        (
            "B1",
            [(10_000, 101.01, True, False)],
            TEN_DAYS_MS,
            "target",
            101.00,
            10_000,
            95.9800,
            96.0200,
            True,
            None,
        ),
        (
            "B2",
            [(9_000, 101.00, True, False), (9_500, 101.05, False, False), (10_000, 101.01, True, False)],
            TEN_DAYS_MS,
            "target",
            101.00,
            10_000,
            95.9800,
            96.0200,
            True,
            None,
        ),
        (
            "B3",
            [
                (2_499, 101.01, True, False),
                (30_000, 99.50, False, False),
                (30_900, 99.40, False, False),
                (31_000, 99.41, False, False),
                (31_001, 99.30, False, False),
            ],
            TEN_DAYS_MS,
            "stop",
            99.40,
            31_000,
            -66.9700,
            -67.0300,
            False,
            None,
        ),
        (
            "B4",
            [(30_000, 99.45, False, False), (40_000, 99.20, False, False)],
            TEN_DAYS_MS,
            "stop",
            99.20,
            40_000,
            -86.9600,
            -87.0400,
            False,
            None,
        ),
        (
            "B5",
            [(30_000, 99.45, True, False), (40_000, 99.60, False, False)],
            TEN_DAYS_MS,
            "stop",
            99.45,
            40_000,
            -61.9725,
            -62.0275,
            False,
            None,
        ),
        (
            "B6",
            [(1_900, 99.40, False, False), (2_400, 99.80, True, False), (10_000, 101.01, True, False)],
            TEN_DAYS_MS,
            "target",
            101.00,
            10_000,
            95.9800,
            96.0200,
            True,
            None,
        ),
        (
            "B7",
            [
                (2_400, 99.45, False, False),
                (2_500, 99.60, True, False),
                (3_500, 99.42, False, False),
                (3_501, 99.00, False, False),
            ],
            TEN_DAYS_MS,
            "stop_at_start",
            99.42,
            3_500,
            -64.9710,
            -65.0290,
            False,
            None,
        ),
        (
            "B8",
            [(10_000, 101.01, True, False), (10_000, 99.50, False, False), (10_500, 99.70, True, False)],
            TEN_DAYS_MS,
            "stop",
            99.50,
            11_000,
            -56.9750,
            -57.0250,
            False,
            None,
        ),
        (
            "B9",
            [(3_600_000, 100.05, True, False), (3_601_000, 100.04, False, False), (3_610_000, 100.06, True, False)],
            TEN_DAYS_MS,
            "rest_60",
            100.05,
            3_610_000,
            0.9990,
            1.0010,
            True,
            False,
        ),
        (
            "B10",
            [
                (3_600_000, 100.05, True, False),
                (3_601_000, 100.04, False, False),
                (3_610_000, 100.05, True, False),
                (3_662_000, 100.01, False, False),
                (3_663_000, 99.98, False, False),
                (3_663_500, 99.97, False, False),
                (3_663_501, 99.90, False, False),
            ],
            TEN_DAYS_MS,
            "ran_out_60",
            99.97,
            3_663_500,
            -9.9985,
            -10.0015,
            False,
            False,
        ),
        (
            "B11",
            [
                (3_600_000, 100.05, True, False),
                (3_601_000, 100.04, False, False),
                (3_602_000, 100.06, True, False),
                (3_610_000, 100.02, True, False),
            ],
            TEN_DAYS_MS,
            "refused_60",
            100.02,
            3_610_000,
            -5.0010,
            -4.9990,
            False,
            False,
        ),
        (
            "B12",
            [
                (3_600_000, 100.05, True, False),
                (3_601_000, 100.04, False, False),
                (3_602_000, 100.05, False, False),
                (3_610_000, 100.02, True, False),
            ],
            TEN_DAYS_MS,
            "refused_60",
            100.02,
            3_610_000,
            -5.0010,
            -4.9990,
            False,
            False,
        ),
        (
            "B13",
            [(3_600_000, 100.08, True, False), (10_000_000, 101.01, True, False)],
            TEN_DAYS_MS,
            "target",
            101.00,
            10_000_000,
            95.9800,
            96.0200,
            True,
            True,
        ),
        (
            "B14",
            [
                (3_600_000, 100.08, True, False),
                (259_201_000, 100.30, False, False),
                (259_201_500, 99.50, False, False),
                (259_202_501, 99.00, False, False),
            ],
            TEN_DAYS_MS,
            "three_days",
            99.50,
            259_202_500,
            -56.9750,
            -57.0250,
            False,
            True,
        ),
        (
            "B15",
            [
                (3_600_000, 100.08, True, False),
                (259_201_000, 100.30, False, False),
                (259_300_000, 100.40, False, False),
            ],
            TEN_DAYS_MS,
            "three_days",
            100.30,
            259_300_000,
            22.9850,
            23.0150,
            False,
            True,
        ),
        (
            "B16",
            [(30_000, 101.50, True, True), (40_000, 99.50, True, True), (40_500, 99.40, False, False)],
            TEN_DAYS_MS,
            "stop",
            99.40,
            41_000,
            -66.9700,
            -67.0300,
            False,
            None,
        ),
        (
            "B17",
            [
                (3_600_000, 100.05, True, False),
                (3_601_000, 100.04, False, False),
                (3_610_000, 100.06, True, True),
                (3_611_000, 100.06, True, False),
            ],
            TEN_DAYS_MS,
            "rest_60",
            100.05,
            3_611_000,
            0.9990,
            1.0010,
            True,
            False,
        ),
        (
            "B18",
            [(20_000, 100.10, True, False), (49_000, 100.20, False, False)],
            50_000,
            "part_end",
            100.20,
            49_000,
            12.9900,
            13.0100,
            False,
            None,
        ),
        (
            "B19",
            [(49_200, 99.45, False, False), (49_900, 99.40, False, False)],
            50_000,
            "part_end",
            99.40,
            49_900,
            -66.9700,
            -67.0300,
            False,
            None,
        ),
        (
            "B20",
            [(48_999, 99.50, False, False), (49_900, 99.40, False, False)],
            50_000,
            "stop",
            99.40,
            49_999,
            -66.9700,
            -67.0300,
            False,
            None,
        ),
    ]

    for label, after_fill, part_end, exp_kind, long_x, exp_end, long_bp, short_bp, resting, exp_ahead in cases:
        tape = _make_tape(BASE_TRADES_LONG + [FILL_LONG] + after_fill, is_buy=is_buy, part_end_ms=part_end)
        r = rest(tape, order)
        assert r == Rest(kind="filled", end_ms=1_500, index=2), f"{label}: {r}"
        ex = hold(tape, order, r, EMPTY_FUNDING)
        exp_x = long_x if is_buy else 200.0 - long_x
        exp_bp = long_bp if is_buy else short_bp
        _assert_exit(
            ex,
            kind=exp_kind,
            price=exp_x,
            end_ms=exp_end,
            expected_bp=exp_bp,
            resting=resting,
            ahead=exp_ahead,
        )


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_position_cases_c1_to_c11(is_buy: bool) -> None:
    order = _touch_order(is_buy=is_buy)

    cases: list[tuple[str, list[TradeRow], int, str, float, int, float, float, bool, bool | None]] = [
        (
            "C1",
            [(2_400, 99.50, False, False), (3_000, 99.60, False, False), (10_000, 101.01, True, False)],
            TEN_DAYS_MS,
            "stop_at_start",
            99.50,
            3_500,
            -56.9750,
            -57.0250,
            False,
            None,
        ),
        (
            "C2",
            [(30_000, 99.50, False, False), (30_500, 99.60, False, False), (31_000, 99.30, False, False)],
            TEN_DAYS_MS,
            "stop",
            99.30,
            31_000,
            -76.9650,
            -77.0350,
            False,
            None,
        ),
        (
            "C3",
            [(49_000, 99.45, False, False), (49_500, 99.40, False, False)],
            50_000,
            "part_end",
            99.40,
            49_500,
            -66.9700,
            -67.0300,
            False,
            None,
        ),
        (
            "C4",
            [(3_600_000, 100.05, True, False), (3_601_000, 100.04, False, False), (3_662_600, 100.01, False, False)],
            3_663_000,
            "part_end",
            100.01,
            3_662_600,
            -6.0005,
            -5.9995,
            False,
            False,
        ),
        (
            "C5",
            [
                (3_600_000, 100.05, True, False),
                (3_601_000, 100.04, False, False),
                (3_662_500, 100.00, False, False),
                (3_670_000, 99.90, False, False),
            ],
            TEN_DAYS_MS,
            "ran_out_60",
            100.00,
            3_663_500,
            -7.0000,
            -7.0000,
            False,
            False,
        ),
        (
            "C6",
            [(2_500, 99.50, False, False), (3_000, 99.45, False, False)],
            TEN_DAYS_MS,
            "stop",
            99.45,
            3_500,
            -61.9725,
            -62.0275,
            False,
            None,
        ),
        (
            "C7",
            [(2_500, 101.01, True, False)],
            TEN_DAYS_MS,
            "target",
            101.00,
            2_500,
            95.9800,
            96.0200,
            True,
            None,
        ),
        (
            "C8",
            [(3_600_000, 100.05, True, False), (3_601_000, 100.04, False, False), (3_602_500, 100.06, True, False)],
            TEN_DAYS_MS,
            "rest_60",
            100.05,
            3_602_500,
            0.9990,
            1.0010,
            True,
            False,
        ),
        (
            "C9",
            [
                (3_600_000, 100.05, True, False),
                (3_601_000, 100.04, False, False),
                (3_602_000, 100.06, True, False),
                (3_602_500, 99.45, False, False),
                (3_603_000, 99.60, True, False),
            ],
            TEN_DAYS_MS,
            "refused_60",
            99.45,
            3_603_500,
            -61.9725,
            -62.0275,
            False,
            False,
        ),
        (
            "C10",
            [(3_600_000, 100.08, True, False)],
            3_601_500,
            "part_end",
            100.08,
            3_600_000,
            0.9960,
            1.0040,
            False,
            None,
        ),
        (
            "C11",
            [(3_600_000, 100.04, True, False)],
            3_602_000,
            "part_end",
            100.04,
            3_600_000,
            -3.0020,
            -2.9980,
            False,
            False,
        ),
    ]

    for label, after_fill, part_end, exp_kind, long_x, exp_end, long_bp, short_bp, resting, exp_ahead in cases:
        tape = _make_tape(BASE_TRADES_LONG + [FILL_LONG] + after_fill, is_buy=is_buy, part_end_ms=part_end)
        r = rest(tape, order)
        assert r == Rest(kind="filled", end_ms=1_500, index=2), f"{label}: {r}"
        ex = hold(tape, order, r, EMPTY_FUNDING)
        exp_x = long_x if is_buy else 200.0 - long_x
        exp_bp = long_bp if is_buy else short_bp
        _assert_exit(
            ex,
            kind=exp_kind,
            price=exp_x,
            end_ms=exp_end,
            expected_bp=exp_bp,
            resting=resting,
            ahead=exp_ahead,
        )


def test_b13_asymmetry_at_100_07() -> None:
    # Long at 100.07: 10000*(100.07 - 100)/100 - 2 - 5*100.07/100 = 7 - 2 - 5.0035 = -0.0035 (not ahead).
    # Mirror short at 99.93: 10000*(100 - 99.93)/100 - 2 - 5*99.93/100 = 7 - 2 - 4.9965 = +0.0035 (ahead).
    rows = BASE_TRADES_LONG + [FILL_LONG, (3_600_000, 100.07, True, False), (10_000_000, 101.01, True, False)]

    long_order = _touch_order(is_buy=True)
    long_tape = _make_tape(rows, is_buy=True)
    long_rest = rest(long_tape, long_order)
    long_ex = hold(long_tape, long_order, long_rest, EMPTY_FUNDING)
    _assert_exit(
        long_ex,
        kind="ran_out_60",
        price=100.07,
        end_ms=10_000_000,
        expected_bp=-0.0035,
        resting=False,
        ahead=False,
    )

    short_order = _touch_order(is_buy=False)
    short_tape = _make_tape(rows, is_buy=False)
    short_rest = rest(short_tape, short_order)
    short_ex = hold(short_tape, short_order, short_rest, EMPTY_FUNDING)
    _assert_exit(
        short_ex,
        kind="target",
        price=99.00,
        end_ms=10_000_000,
        expected_bp=96.0200,
        resting=True,
        ahead=True,
    )


# ---------------------------------------------------------------------------
# Additional hand-worked cases (both long and mirror)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_extra_boundaries_and_clock_precedence(is_buy: bool) -> None:
    order = _touch_order(is_buy=is_buy)

    # 1. Stop during [H, H + 1000): H = 3,601,500, stop at 3,601,800, low 99.30 at 3,602,300 -> end 3,602,800.
    #    Long: -70 - 2 - 5*99.30/100 = -76.9650. Mirror (X = 100.70): -70 - 2 - 5*100.70/100 = -77.0350.
    t1 = _make_tape(
        BASE_TRADES_LONG
        + [
            FILL_LONG,
            (3_600_000, 100.04, True, False),
            (3_601_800, 99.40, False, False),
            (3_602_300, 99.30, True, False),
        ],
        is_buy=is_buy,
    )
    e1 = hold(t1, order, rest(t1, order), EMPTY_FUNDING)
    _assert_exit(
        e1,
        kind="stop",
        price=99.30 if is_buy else 100.70,
        end_ms=3_602_800,
        expected_bp=-76.9650 if is_buy else -77.0350,
        resting=False,
        ahead=False,
    )

    # 2. Stop during resting minute: H+1000 = 3,602,500, stop at 3,610,000, low 99.45 at 3,610,500 -> end 3,611,000.
    #    Long: -55 - 2 - 4.9725 = -61.9725. Mirror (X = 100.55): -62.0275.
    t2 = _make_tape(
        BASE_TRADES_LONG
        + [
            FILL_LONG,
            (3_600_000, 100.05, True, False),
            (3_601_000, 100.04, False, False),
            (3_610_000, 99.50, False, False),
            (3_610_500, 99.45, True, False),
        ],
        is_buy=is_buy,
    )
    e2 = hold(t2, order, rest(t2, order), EMPTY_FUNDING)
    _assert_exit(
        e2,
        kind="stop",
        price=99.45 if is_buy else 100.55,
        end_ms=3_611_000,
        expected_bp=-61.9725 if is_buy else -62.0275,
        resting=False,
        ahead=False,
    )

    # 3. Stop in same ms as fill of resting exit (rule 14): stop wins.
    #    Long: -60 - 2 - 4.9700 = -66.9700. Mirror (X = 100.60): -67.0300.
    t3 = _make_tape(
        BASE_TRADES_LONG
        + [
            FILL_LONG,
            (3_600_000, 100.05, True, False),
            (3_601_000, 100.04, False, False),
            (3_610_000, 100.06, True, False),
            (3_610_000, 99.50, False, False),
            (3_610_400, 99.40, False, False),
        ],
        is_buy=is_buy,
    )
    e3 = hold(t3, order, rest(t3, order), EMPTY_FUNDING)
    _assert_exit(
        e3,
        kind="stop",
        price=99.40 if is_buy else 100.60,
        end_ms=3_611_000,
        expected_bp=-66.9700 if is_buy else -67.0300,
        resting=False,
        ahead=False,
    )

    # 4. Stop at exact H + 61,000 (3,662,500): trades of that ms come before ran_out_60.
    #    Long: -60 - 2 - 4.9700 = -66.9700. Mirror: -67.0300.
    t4 = _make_tape(
        BASE_TRADES_LONG
        + [
            FILL_LONG,
            (3_600_000, 100.05, True, False),
            (3_601_000, 100.04, False, False),
            (3_662_500, 99.45, False, False),
            (3_663_000, 99.40, True, False),
        ],
        is_buy=is_buy,
    )
    e4 = hold(t4, order, rest(t4, order), EMPTY_FUNDING)
    _assert_exit(
        e4,
        kind="stop",
        price=99.40 if is_buy else 100.60,
        end_ms=3_663_500,
        expected_bp=-66.9700 if is_buy else -67.0300,
        resting=False,
        ahead=False,
    )

    # 5. Resting exit fill at exact H + 61,000 (3,662,500).
    #    Long: 5 - 2 - 2.0010 = 0.9990. Mirror: 1.0010.
    t5 = _make_tape(
        BASE_TRADES_LONG
        + [
            FILL_LONG,
            (3_600_000, 100.05, True, False),
            (3_601_000, 100.04, False, False),
            (3_662_500, 100.06, True, False),
        ],
        is_buy=is_buy,
    )
    e5 = hold(t5, order, rest(t5, order), EMPTY_FUNDING)
    _assert_exit(
        e5,
        kind="rest_60",
        price=100.05 if is_buy else 99.95,
        end_ms=3_662_500,
        expected_bp=0.9990 if is_buy else 1.0010,
        resting=True,
        ahead=False,
    )

    # 6. Target trade at exact H (3,601,500) when NOT ahead: target is gone; 101.01 refuses resting exit at H+1000.
    #    Clock exit at 3,602,500 takes min(101.01, 100.02) = 100.02 at 3,610,000.
    #    Long: 2 - 2 - 5.0010 = -5.0010. Mirror: -4.9990.
    t6 = _make_tape(
        BASE_TRADES_LONG
        + [
            FILL_LONG,
            (3_600_000, 100.05, True, False),
            (3_601_000, 100.04, False, False),
            (H_MS, 101.01, True, False),
            (3_610_000, 100.02, True, False),
        ],
        is_buy=is_buy,
    )
    e6 = hold(t6, order, rest(t6, order), EMPTY_FUNDING)
    _assert_exit(
        e6,
        kind="refused_60",
        price=100.02 if is_buy else 99.98,
        end_ms=3_610_000,
        expected_bp=-5.0010 if is_buy else -4.9990,
        resting=False,
        ahead=False,
    )

    # 7. Target trade at exact H (3,601,500) when AHEAD: target counts at H.
    #    Long: 95.9800. Mirror: 96.0200.
    t7 = _make_tape(
        BASE_TRADES_LONG + [FILL_LONG, (3_600_000, 100.08, True, False), (H_MS, 101.01, True, False)],
        is_buy=is_buy,
    )
    e7 = hold(t7, order, rest(t7, order), EMPTY_FUNDING)
    _assert_exit(
        e7,
        kind="target",
        price=101.00 if is_buy else 99.00,
        end_ms=H_MS,
        expected_bp=95.9800 if is_buy else 96.0200,
        resting=True,
        ahead=True,
    )

    # 8. Stop 300 ms before H: crossing exit goes on past H, nothing asked at H (ahead is None).
    t8 = _make_tape(
        BASE_TRADES_LONG
        + [
            FILL_LONG,
            (3_600_000, 100.08, True, False),
            (H_MS - 300, 99.45, False, False),
            (H_MS + 100, 99.40, True, False),
        ],
        is_buy=is_buy,
    )
    e8 = hold(t8, order, rest(t8, order), EMPTY_FUNDING)
    _assert_exit(
        e8,
        kind="stop",
        price=99.40 if is_buy else 100.60,
        end_ms=H_MS + 700,
        expected_bp=-66.9700 if is_buy else -67.0300,
        resting=False,
        ahead=None,
    )

    # 9. Stop 300 ms before three days: crossing exit goes on past three days, kind is stop (not three_days).
    t9 = _make_tape(
        BASE_TRADES_LONG
        + [
            FILL_LONG,
            (3_600_000, 100.08, True, False),
            (THREE_D_MS - 300, 99.45, False, False),
            (THREE_D_MS + 100, 99.40, True, False),
        ],
        is_buy=is_buy,
    )
    e9 = hold(t9, order, rest(t9, order), EMPTY_FUNDING)
    _assert_exit(
        e9,
        kind="stop",
        price=99.40 if is_buy else 100.60,
        end_ms=THREE_D_MS + 700,
        expected_bp=-66.9700 if is_buy else -67.0300,
        resting=False,
        ahead=True,
    )

    # 10. Last crossing buyer before H lies before entry: (-500, 100.02 B) is reused as resting exit price.
    #     Long: 10000*(100.02 - 100)/100 - 2 - 2*100.02/100 = 2 - 2 - 2.0004 = -2.0004.
    #     Mirror (X = 99.98): 2 - 2 - 2*99.98/100 = -1.9996.
    t10 = _make_tape(
        BASE_TRADES_LONG + [FILL_LONG, (3_600_000, 100.00, False, False), (3_610_000, 100.03, True, False)],
        is_buy=is_buy,
    )
    e10 = hold(t10, order, rest(t10, order), EMPTY_FUNDING)
    _assert_exit(
        e10,
        kind="rest_60",
        price=100.02 if is_buy else 99.98,
        end_ms=3_610_000,
        expected_bp=-2.0004 if is_buy else -1.9996,
        resting=True,
        ahead=False,
    )


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_funding_boundaries_and_ahead_flip(is_buy: bool) -> None:
    order = _touch_order(is_buy=is_buy)

    # Funding times at F (excluded), F+1 (included), end-1 (included), end (excluded), with both signs.
    # Long raw tape: last < 1501 is 99.99, last < 9999 is 100.50.
    #   funding_bp = 10000*0.0002*99.99/100 + 10000*(-0.0001)*100.50/100 = 1.9998 - 1.0050 = 0.9948.
    #   long result = 95.9800 - 0.9948 = 94.9852.
    # Mirror raw tape: last < 1501 is 100.01, last < 9999 is 99.50.
    #   funding_bp = 10000*0.0002*100.01/100 + 10000*(-0.0001)*99.50/100 = 2.0002 - 0.9950 = 1.0052.
    #   mirror result = 96.0200 + 1.0052 = 97.0252.
    fund = FundingHistory(
        times_ms=np.array([1_500, 1_501, 9_999, 10_000], dtype=np.int64),
        rates=np.array([0.0100, 0.0002, -0.0001, 0.0100], dtype=np.float64),
    )
    tape = _make_tape(
        BASE_TRADES_LONG + [FILL_LONG, (5_000, 100.50, True, False), (10_000, 101.01, True, False)],
        is_buy=is_buy,
    )
    r = rest(tape, order)
    ex = hold(tape, order, r, fund)
    exp_fund = 0.9948 if is_buy else 1.0052
    exp_bp = 94.9852 if is_buy else 97.0252
    assert math.isclose(ex.funding_bp, exp_fund, rel_tol=0.0, abs_tol=1e-4)
    _assert_exit(
        ex,
        kind="target",
        price=101.00 if is_buy else 99.00,
        end_ms=10_000,
        expected_bp=exp_bp,
        resting=True,
        ahead=None,
    )

    # Ahead turning on funding alone.
    # Long at 100.08: +0.9960 without funding; rate +0.0001 at z=1,800,000 gives +0.9999 funding -> -0.0039.
    # Short mirror at 99.92: +1.0040 without funding; rate -0.00011 gives -1.10011 funding -> -0.09611.
    rate_flip = 0.0001 if is_buy else -0.00011
    fund_flip = FundingHistory(
        times_ms=np.array([1_800_000], dtype=np.int64),
        rates=np.array([rate_flip], dtype=np.float64),
    )
    flip_tape = _make_tape(
        BASE_TRADES_LONG + [FILL_LONG, (3_600_000, 100.08, True, False), (10_000_000, 101.01, True, False)],
        is_buy=is_buy,
    )
    flip_ex = hold(flip_tape, order, rest(flip_tape, order), fund_flip)
    # Long: 0.9960 - 0.9999 = -0.0039. Mirror: 1.0040 + (-1.10011) = -0.09611.
    _assert_exit(
        flip_ex,
        kind="ran_out_60",
        price=100.08 if is_buy else 99.92,
        end_ms=10_000_000,
        expected_bp=-0.0039 if is_buy else -0.09611,
        resting=False,
        ahead=False,
    )


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_part_end_in_every_state(is_buy: bool) -> None:
    order = _touch_order(is_buy=is_buy)

    # Before G (G = 2,500, part_end = 2,000). Long: 20 - 2 - 5.01 = 12.9900. Mirror: 13.0100.
    t_pre_g = _make_tape(BASE_TRADES_LONG + [FILL_LONG, (1_800, 100.20, True, False)], is_buy=is_buy, part_end_ms=2_000)
    _assert_exit(
        hold(t_pre_g, order, rest(t_pre_g, order), EMPTY_FUNDING),
        kind="part_end",
        price=100.20 if is_buy else 99.80,
        end_ms=1_800,
        expected_bp=12.9900 if is_buy else 13.0100,
        resting=False,
        ahead=None,
    )

    # Filled by the very last trade of the part. Long: -1 - 2 - 4.9995 = -7.9995. Mirror: -8.0005.
    t_last = _make_tape(BASE_TRADES_LONG + [FILL_LONG], is_buy=is_buy, part_end_ms=2_000)
    r_last = rest(t_last, order)
    assert r_last == Rest(kind="filled", end_ms=1_500, index=2)
    _assert_exit(
        hold(t_last, order, r_last, EMPTY_FUNDING),
        kind="part_end",
        price=99.99 if is_buy else 100.01,
        end_ms=1_500,
        expected_bp=-7.9995 if is_buy else -8.0005,
        resting=False,
        ahead=None,
    )

    # In the resting minute (part_end = 3,620,000). Long: 2 - 2 - 5.0010 = -5.0010. Mirror: -4.9990.
    t_rest = _make_tape(
        BASE_TRADES_LONG
        + [
            FILL_LONG,
            (3_600_000, 100.05, True, False),
            (3_601_000, 100.04, False, False),
            (3_610_000, 100.02, False, False),
        ],
        is_buy=is_buy,
        part_end_ms=3_620_000,
    )
    _assert_exit(
        hold(t_rest, order, rest(t_rest, order), EMPTY_FUNDING),
        kind="part_end",
        price=100.02 if is_buy else 99.98,
        end_ms=3_610_000,
        expected_bp=-5.0010 if is_buy else -4.9990,
        resting=False,
        ahead=False,
    )

    # After H when ahead (part_end = 5,000,000). Long: 12.9900. Mirror: 13.0100.
    t_ahead = _make_tape(
        BASE_TRADES_LONG + [FILL_LONG, (3_600_000, 100.08, True, False), (4_500_000, 100.20, False, False)],
        is_buy=is_buy,
        part_end_ms=5_000_000,
    )
    _assert_exit(
        hold(t_ahead, order, rest(t_ahead, order), EMPTY_FUNDING),
        kind="part_end",
        price=100.20 if is_buy else 99.80,
        end_ms=4_500_000,
        expected_bp=12.9900 if is_buy else 13.0100,
        resting=False,
        ahead=True,
    )


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_delay_ms_3000_through_position(is_buy: bool) -> None:
    # delay_ms = 3,000: A = 3,000, fill at F = 3,500, G = 6,500, H = 3,603,500,
    # r_start = 3,606,500, r_end = 3,666,500, three_days = 259,203,500. Crossing window stays 1,000 ms.
    order = _touch_order(is_buy=is_buy)
    fill = (3_500, 99.99, False, False)

    # stop_at_start uses G = 6,500 and 1,000 ms crossing window [6,500, 7,500].
    # Long: -60 - 2 - 4.9700 = -66.9700. Mirror: -67.0300.
    t_g = _make_tape(
        BASE_TRADES_LONG
        + [fill, (6_400, 99.45, False, False), (7_500, 99.40, True, False), (7_501, 99.00, False, False)],
        is_buy=is_buy,
    )
    r_g = rest(t_g, order, delay_ms=3_000)
    assert r_g == Rest(kind="filled", end_ms=3_500, index=2)
    _assert_exit(
        hold(t_g, order, r_g, EMPTY_FUNDING, delay_ms=3_000),
        kind="stop_at_start",
        price=99.40 if is_buy else 100.60,
        end_ms=7_500,
        expected_bp=-66.9700 if is_buy else -67.0300,
        resting=False,
        ahead=None,
    )

    # Refused at H + 3,000 = 3,606,500 by trade at 3,605,000; 1,000 ms crossing window [3,606,500, 3,607,500].
    # Long: 2 - 2 - 5.0010 = -5.0010. Mirror: -4.9990.
    t_ref = _make_tape(
        BASE_TRADES_LONG
        + [
            fill,
            (3_602_000, 100.05, True, False),
            (3_603_000, 100.04, False, False),
            (3_605_000, 100.06, True, False),
            (3_607_500, 100.02, True, False),
            (3_607_501, 99.90, False, False),
        ],
        is_buy=is_buy,
    )
    _assert_exit(
        hold(t_ref, order, rest(t_ref, order, delay_ms=3_000), EMPTY_FUNDING, delay_ms=3_000),
        kind="refused_60",
        price=100.02 if is_buy else 99.98,
        end_ms=3_607_500,
        expected_bp=-5.0010 if is_buy else -4.9990,
        resting=False,
        ahead=False,
    )

    # ran_out_60 at H + 63,000 = 3,666,500; 1,000 ms crossing window [3,666,500, 3,667,500].
    # Long: -3 - 2 - 4.9985 = -9.9985. Mirror: -10.0015.
    t_ro = _make_tape(
        BASE_TRADES_LONG
        + [
            fill,
            (3_602_000, 100.05, True, False),
            (3_603_000, 100.04, False, False),
            (3_666_500, 100.05, True, False),
            (3_667_500, 99.97, False, False),
            (3_667_501, 99.90, False, False),
        ],
        is_buy=is_buy,
    )
    _assert_exit(
        hold(t_ro, order, rest(t_ro, order, delay_ms=3_000), EMPTY_FUNDING, delay_ms=3_000),
        kind="ran_out_60",
        price=99.97 if is_buy else 100.03,
        end_ms=3_667_500,
        expected_bp=-9.9985 if is_buy else -10.0015,
        resting=False,
        ahead=False,
    )

    # three_days at F + 259,200,000 = 259,203,500; 1,000 ms crossing window [259,203,500, 259,204,500].
    # Long: -50 - 2 - 4.9750 = -56.9750. Mirror: -57.0250.
    t_3d = _make_tape(
        BASE_TRADES_LONG
        + [
            fill,
            (3_602_000, 100.08, True, False),
            (259_203_000, 100.30, False, False),
            (259_204_500, 99.50, False, False),
            (259_204_501, 99.00, False, False),
        ],
        is_buy=is_buy,
    )
    _assert_exit(
        hold(t_3d, order, rest(t_3d, order, delay_ms=3_000), EMPTY_FUNDING, delay_ms=3_000),
        kind="three_days",
        price=99.50 if is_buy else 100.50,
        end_ms=259_204_500,
        expected_bp=-56.9750 if is_buy else -57.0250,
        resting=False,
        ahead=True,
    )


def test_tape_short_error_and_validation() -> None:
    rows = BASE_TRADES_LONG + [FILL_LONG, (10_000, 101.01, True, False)]

    # 1. last_before: one ms too short raises, exact loaded_end_ms answers; no prior trade raises.
    with pytest.raises(TapeShortError):
        _make_tape(rows, loaded_end_ms=999).last_before(1_000)
    assert _make_tape(rows, loaded_end_ms=1_000).last_before(1_000) == 1
    with pytest.raises(TapeShortError):
        _make_tape(rows, loaded_end_ms=10_000).last_before(-500)

    # 2. last_with_side_before: one ms too short raises, exact answers; missing side raises.
    with pytest.raises(TapeShortError):
        _make_tape(rows, loaded_end_ms=999).last_with_side_before(1_000, True)
    assert _make_tape(rows, loaded_end_ms=1_000).last_with_side_before(1_000, True) == 0
    with pytest.raises(TapeShortError):
        _make_tape([(-300, 100.00, False, False)], loaded_end_ms=1_000).last_with_side_before(1_000, True)

    # 3. slice_bounds exclusive and inclusive.
    with pytest.raises(TapeShortError):
        _make_tape(rows, loaded_end_ms=999).slice_bounds(0, 1_000, inclusive=False)
    assert _make_tape(rows, loaded_end_ms=1_000).slice_bounds(0, 1_000, inclusive=False) == (2, 2)
    with pytest.raises(TapeShortError):
        _make_tape(rows, loaded_end_ms=1_000).slice_bounds(0, 1_000, inclusive=True)
    assert _make_tape(rows, loaded_end_ms=1_001).slice_bounds(0, 1_000, inclusive=True) == (2, 2)
    assert _make_tape(rows, loaded_end_ms=1_501).slice_bounds(-500, 1_500, inclusive=True) == (0, 3)
    assert _make_tape(rows, loaded_end_ms=1_500).slice_bounds(-500, 1_500, inclusive=False) == (0, 2)

    # 4. next_after.
    with pytest.raises(TapeShortError):
        _make_tape(rows, loaded_end_ms=10_000).next_after(2)
    with pytest.raises(TapeShortError):
        _make_tape(rows, loaded_end_ms=20_000).next_after(3)
    assert _make_tape(rows, loaded_end_ms=10_001).next_after(2) == 3

    # 5. first_at_or_after.
    with pytest.raises(TapeShortError):
        _make_tape(rows, loaded_end_ms=10_000).first_at_or_after(10_000)
    assert _make_tape(rows, loaded_end_ms=10_001).first_at_or_after(10_000) == 3

    # 6. require_end.
    with pytest.raises(TapeShortError):
        _make_tape(rows, part_end_ms=20_000, loaded_end_ms=19_999).require_end()
    _make_tape(rows, part_end_ms=20_000, loaded_end_ms=20_000).require_end()

    # 7. Short tape NOT asked beyond its end answers cleanly in rest, hold, and funding_bp.
    order = _touch_order(is_buy=True)
    gap_short = _make_tape(BASE_TRADES_LONG + [(500, 100.01, True, True)], part_end_ms=100_000, loaded_end_ms=600)
    assert rest(gap_short, order) == Rest(kind="gap", end_ms=500, index=-1)

    fill_short = _make_tape(BASE_TRADES_LONG + [FILL_LONG], part_end_ms=100_000, loaded_end_ms=1_501)
    r_short = rest(fill_short, order)
    assert r_short == Rest(kind="filled", end_ms=1_500, index=2)

    tb_short = _make_tape(
        BASE_TRADES_LONG + [(200, 101.01, True, False)],
        part_end_ms=100_000,
        loaded_end_ms=2_000,
    )
    assert rest(tb_short, _laid_order(is_buy=True)) == Rest(kind="taken_back", end_ms=2_000, index=-1)

    target_short = _make_tape(rows, part_end_ms=100_000, loaded_end_ms=10_001)
    assert hold(target_short, order, rest(target_short, order), EMPTY_FUNDING).kind == "target"

    stop_rows_bare = BASE_TRADES_LONG + [FILL_LONG, (10_000, 99.45, False, False)]
    stop_rows = stop_rows_bare + [(10_500, 99.60, True, False)]
    t_stop_short = _make_tape(stop_rows, part_end_ms=100_000, loaded_end_ms=11_000)
    r_stop_short = rest(t_stop_short, order)
    with pytest.raises(TapeShortError):
        hold(t_stop_short, order, r_stop_short, EMPTY_FUNDING)
    t_stop_ok = _make_tape(stop_rows, part_end_ms=100_000, loaded_end_ms=11_001)
    ex_stop_ok = hold(t_stop_ok, order, rest(t_stop_ok, order), EMPTY_FUNDING)
    assert ex_stop_ok.kind == "stop"
    assert math.isclose(ex_stop_ok.price, 99.45, rel_tol=0.0, abs_tol=1e-9)
    assert ex_stop_ok.end_ms == 11_000
    t_stop_no_next = _make_tape(stop_rows_bare, part_end_ms=100_000, loaded_end_ms=11_001)
    r_stop_no_next = rest(t_stop_no_next, order)
    with pytest.raises(TapeShortError):
        hold(t_stop_no_next, order, r_stop_no_next, EMPTY_FUNDING)

    fund = FundingHistory(times_ms=np.array([5_000], dtype=np.int64), rates=np.array([0.0001], dtype=np.float64))
    with pytest.raises(TapeShortError):
        funding_bp(_make_tape(rows, loaded_end_ms=4_999), fund, 1_500, 10_000, 100.00)
    assert math.isclose(
        funding_bp(_make_tape(rows, loaded_end_ms=5_000), fund, 1_500, 10_000, 100.00),
        0.9999,
        rel_tol=0.0,
        abs_tol=1e-4,
    )

    # 8. Tape construction refusals.
    with pytest.raises(ValueError):
        Tape(
            rt=np.array([1, 2], dtype=np.int64),
            price=np.array([100.0], dtype=np.float64),
            buyer_crossed=np.array([True, False], dtype=np.bool_),
            gap=np.array([False, False], dtype=np.bool_),
            loaded_end_ms=10,
            part_end_ms=10,
        )
    with pytest.raises(ValueError):
        Tape(
            rt=np.array([10, 9], dtype=np.int64),
            price=np.array([100.0, 100.0], dtype=np.float64),
            buyer_crossed=np.array([True, False], dtype=np.bool_),
            gap=np.array([False, False], dtype=np.bool_),
            loaded_end_ms=20,
            part_end_ms=20,
        )
    with pytest.raises(ValueError):
        Tape(
            rt=np.array([10], dtype=np.int64),
            price=np.array([100.0], dtype=np.float64),
            buyer_crossed=np.array([True], dtype=np.bool_),
            gap=np.array([False], dtype=np.bool_),
            loaded_end_ms=21,
            part_end_ms=20,
        )
    with pytest.raises(ValueError):
        Tape(
            rt=np.array([20], dtype=np.int64),
            price=np.array([100.0], dtype=np.float64),
            buyer_crossed=np.array([True], dtype=np.bool_),
            gap=np.array([False], dtype=np.bool_),
            loaded_end_ms=20,
            part_end_ms=20,
        )
    for bad_price in (float("nan"), 0.0, float("inf")):
        with pytest.raises(ValueError):
            Tape(
                rt=np.array([10], dtype=np.int64),
                price=np.array([bad_price], dtype=np.float64),
                buyer_crossed=np.array([True], dtype=np.bool_),
                gap=np.array([False], dtype=np.bool_),
                loaded_end_ms=20,
                part_end_ms=20,
            )


def test_order_delay_and_hold_refusals() -> None:
    # Order target or stop on the wrong side, price of 0, and negative rest_s on each side.
    with pytest.raises(ValueError):
        Order(is_buy=True, s=0, price=100.00, rest_s=60, target=99.99, stop=99.50)
    with pytest.raises(ValueError):
        Order(is_buy=False, s=0, price=100.00, rest_s=60, target=100.01, stop=100.50)
    with pytest.raises(ValueError):
        Order(is_buy=True, s=0, price=100.00, rest_s=60, target=101.00, stop=100.01)
    with pytest.raises(ValueError):
        Order(is_buy=False, s=0, price=100.00, rest_s=60, target=99.00, stop=99.99)
    with pytest.raises(ValueError):
        Order(is_buy=True, s=0, price=0.0, rest_s=60, target=101.00, stop=99.50)
    with pytest.raises(ValueError):
        Order(is_buy=False, s=0, price=0.0, rest_s=60, target=99.00, stop=100.50)
    with pytest.raises(ValueError):
        Order(is_buy=True, s=0, price=100.00, rest_s=-1, target=101.00, stop=99.50)
    with pytest.raises(ValueError):
        Order(is_buy=False, s=0, price=100.00, rest_s=-1, target=99.00, stop=100.50)

    order = _touch_order(is_buy=True)
    tape = _make_tape(BASE_TRADES_LONG + [FILL_LONG, (10_000, 101.01, True, False)], is_buy=True)
    r = rest(tape, order)
    assert r.kind == "filled"

    # delay_ms = 0 is refused by both rest and hold.
    with pytest.raises(ValueError):
        rest(tape, order, delay_ms=0)
    with pytest.raises(ValueError):
        hold(tape, order, r, EMPTY_FUNDING, delay_ms=0)

    # hold refuses a Rest that is not filled.
    with pytest.raises(ValueError):
        hold(tape, order, Rest(kind="ran_out", end_ms=61_000, index=-1), EMPTY_FUNDING)


# ---------------------------------------------------------------------------
# C. Slow second way: one loop over trades with a state, no searchsorted,
#    no function of horizon.st1.searchreplay
# ---------------------------------------------------------------------------


def _slow_result(is_buy: bool, entry: float, exit_p: float, resting: bool, f_bp: float) -> float:
    f = 2.0 if resting else 5.0
    if is_buy:
        return 10_000.0 * (exit_p - entry) / entry - 2.0 - f * exit_p / entry - f_bp
    return 10_000.0 * (entry - exit_p) / entry - 2.0 - f * exit_p / entry + f_bp


def _slow_funding(
    rt: list[int],
    price: list[float],
    f_times: list[int],
    f_rates: list[float],
    fill_ms: int,
    end_ms: int,
    entry: float,
) -> float:
    total = 0.0
    for z, rate in zip(f_times, f_rates, strict=True):
        if fill_ms < z < end_ms:
            last_p = None
            for t, p in zip(rt, price, strict=True):
                if t < z:
                    last_p = p
                else:
                    break
            assert last_p is not None
            total += 10_000.0 * rate * last_p / entry
    return total


def _slow_replay(
    rt: list[int],
    price: list[float],
    bc: list[bool],
    gap: list[bool],
    part_end_ms: int,
    *,
    is_buy: bool,
    s: int,
    order_price: float,
    rest_s: int,
    target: float,
    stop: float,
    take_back: float | None,
    f_times: list[int],
    f_rates: list[float],
    mu: float | None,
    delay_ms: int,
) -> tuple[tuple[str, int, int], tuple[str, float, bool, int, float, float, bool | None] | None]:
    """Independent single-loop reference implementation straight from draft 12."""
    post_ms = 1_000 * s
    active_ms = post_ms + delay_ms
    order_end_ms = active_ms + 1_000 * rest_s
    tb_limit_ms = 1_000 * (s + rest_s)

    tb_end_ms: int | None = None
    last_before_a: tuple[float, bool] | None = None
    refused_checked = False
    rest_out: tuple[str, int, int] | None = None

    for i in range(len(rt)):
        t = rt[i]
        p = price[i]
        b = bc[i]
        g = gap[i]
        if t < post_ms:
            last_before_a = (p, b)
            continue
        if t < active_ms:
            if g:
                rest_out = ("gap", t, -1)
                break
            if take_back is not None and t < tb_limit_ms and tb_end_ms is None:
                if (is_buy and p > take_back) or (not is_buy and p < take_back):
                    tb_end_ms = (t // 1_000 + 1) * 1_000 + delay_ms
            last_before_a = (p, b)
            continue
        if not refused_checked:
            refused_checked = True
            assert last_before_a is not None
            lp, lb = last_before_a
            ref = (
                (lp < order_price or (lp == order_price and lb))
                if is_buy
                else (lp > order_price or (lp == order_price and not lb))
            )
            if ref:
                rest_out = ("refused", active_ms, -1)
                break
        if tb_end_ms is not None and tb_end_ms <= order_end_ms and t >= tb_end_ms:
            rest_out = ("taken_back", tb_end_ms, -1)
            break
        if t > order_end_ms:
            rest_out = ("ran_out", order_end_ms, -1)
            break
        if g:
            rest_out = ("gap", t, -1)
            break
        if (is_buy and (not b) and p < order_price) or ((not is_buy) and b and p > order_price):
            rest_out = ("filled", t, i)
            break
        if take_back is not None and t < tb_limit_ms and tb_end_ms is None:
            if (is_buy and p > take_back) or (not is_buy and p < take_back):
                tb_end_ms = (t // 1_000 + 1) * 1_000 + delay_ms

    if rest_out is None:
        if not refused_checked:
            assert last_before_a is not None
            lp, lb = last_before_a
            ref = (
                (lp < order_price or (lp == order_price and lb))
                if is_buy
                else (lp > order_price or (lp == order_price and not lb))
            )
            if ref:
                rest_out = ("refused", active_ms, -1)
        if rest_out is None:
            if tb_end_ms is not None and tb_end_ms <= order_end_ms:
                rest_out = ("taken_back", tb_end_ms, -1)
            else:
                rest_out = ("ran_out", order_end_ms, -1)

    if rest_out[0] != "filled":
        return rest_out, None

    fill_ms = rest_out[1]
    g_ms = fill_ms + delay_ms
    h_ms = fill_ms + 3_600_000
    r_start_ms = h_ms + delay_ms
    r_end_ms = r_start_ms + 60_000
    d3_ms = fill_ms + 259_200_000

    def adj_p(idx: int) -> float:
        raw = price[idx]
        if mu is not None and mu != 0.0 and rt[idx] > fill_ms:
            return float(raw * np.exp(-mu * float(rt[idx] - fill_ms)))
        return raw

    def is_stop(ap: float) -> bool:
        return ap <= stop if is_buy else ap >= stop

    def is_target(ap: float, b: bool, g: bool) -> bool:
        return (not g) and ((b and ap > target) if is_buy else ((not b) and ap < target))

    def is_rest_fill(ap: float, b: bool, g: bool, rp: float) -> bool:
        return (not g) and ((b and ap > rp) if is_buy else ((not b) and ap < rp))

    def worse(a: float, b: float) -> bool:
        return a < b if is_buy else a > b

    def finish(kind: str, xp: float, resting: bool, end_ms: int, ahead: bool | None):
        fb = _slow_funding(rt, price, f_times, f_rates, fill_ms, end_ms, order_price)
        rb = _slow_result(is_buy, order_price, xp, resting, fb)
        return rest_out, (kind, xp, resting, end_ms, fb, rb, ahead)

    state = "before_g"
    last_ap = 0.0
    last_b = False
    last_exit_side_ap = 0.0
    last_before_r_end_ap: float | None = None
    at_r_end_worst_ap: float | None = None
    ahead: bool | None = None
    rest_price = 0.0
    cross_kind = ""
    cross_end_ms = 0
    cross_ap = 0.0
    cross_has_in_win = False
    pending_fill: tuple[str, float, int] | None = None

    for i in range(len(rt)):
        t = rt[i]
        ap = adj_p(i)
        b = bc[i]
        g = gap[i]

        if pending_fill is not None and t > pending_fill[2]:
            return finish(pending_fill[0], pending_fill[1], True, pending_fill[2], ahead)

        if state == "crossing":
            if cross_end_ms >= part_end_ms:
                break
            if t <= cross_end_ms:
                cross_has_in_win = True
                if worse(ap, cross_ap):
                    cross_ap = ap
            else:
                if cross_has_in_win:
                    return finish(cross_kind, cross_ap, False, cross_end_ms, ahead)
                if worse(ap, cross_ap):
                    cross_ap = ap
                return finish(cross_kind, cross_ap, False, t, ahead)
            last_ap = ap
            last_b = b
            if b == is_buy:
                last_exit_side_ap = ap
            continue

        if pending_fill is not None:
            if is_stop(ap):
                pending_fill = None
                state = "crossing"
                cross_kind = "stop"
                cross_end_ms = t + 1_000
                cross_ap = ap
                cross_has_in_win = False
                if cross_end_ms >= part_end_ms:
                    break
            last_ap = ap
            last_b = b
            if b == is_buy:
                last_exit_side_ap = ap
            continue

        while state != "crossing":
            if state == "before_g" and t >= g_ms:
                if is_stop(last_ap):
                    state = "crossing"
                    cross_kind = "stop_at_start"
                    cross_end_ms = g_ms + 1_000
                    cross_ap = last_ap
                    cross_has_in_win = False
                    break
                state = "open"
                continue
            if state == "open" and t >= h_ms:
                f_h = _slow_funding(rt, price, f_times, f_rates, fill_ms, h_ms, order_price)
                r_h = _slow_result(is_buy, order_price, last_ap, False, f_h)
                if r_h > 0.0:
                    ahead = True
                    state = "ahead_open"
                else:
                    ahead = False
                    rest_price = last_exit_side_ap
                    state = "resting_wait"
                continue
            if state == "resting_wait" and t >= r_start_ms:
                ref = (
                    (last_ap > rest_price or (last_ap == rest_price and not last_b))
                    if is_buy
                    else (last_ap < rest_price or (last_ap == rest_price and last_b))
                )
                if ref:
                    state = "crossing"
                    cross_kind = "refused_60"
                    cross_end_ms = r_start_ms + 1_000
                    cross_ap = last_ap
                    cross_has_in_win = False
                    break
                state = "resting"
                continue
            if state == "resting" and t > r_end_ms:
                state = "crossing"
                cross_kind = "ran_out_60"
                cross_end_ms = r_end_ms + 1_000
                assert last_before_r_end_ap is not None
                if at_r_end_worst_ap is not None:
                    cross_ap = (
                        at_r_end_worst_ap if worse(at_r_end_worst_ap, last_before_r_end_ap) else last_before_r_end_ap
                    )
                    cross_has_in_win = True
                else:
                    cross_ap = last_before_r_end_ap
                    cross_has_in_win = False
                break
            if state == "ahead_open" and t >= d3_ms:
                state = "crossing"
                cross_kind = "three_days"
                cross_end_ms = d3_ms + 1_000
                cross_ap = last_ap
                cross_has_in_win = False
                break
            break

        if state == "crossing":
            if cross_end_ms >= part_end_ms:
                break
            if t <= cross_end_ms:
                cross_has_in_win = True
                if worse(ap, cross_ap):
                    cross_ap = ap
            else:
                if cross_has_in_win:
                    return finish(cross_kind, cross_ap, False, cross_end_ms, ahead)
                if worse(ap, cross_ap):
                    cross_ap = ap
                return finish(cross_kind, cross_ap, False, t, ahead)
        elif state in ("open", "ahead_open"):
            if is_stop(ap):
                state = "crossing"
                cross_kind = "stop"
                cross_end_ms = t + 1_000
                cross_ap = ap
                cross_has_in_win = False
                if cross_end_ms >= part_end_ms:
                    break
            elif is_target(ap, b, g):
                pending_fill = ("target", target, t)
        elif state == "resting_wait":
            if is_stop(ap):
                state = "crossing"
                cross_kind = "stop"
                cross_end_ms = t + 1_000
                cross_ap = ap
                cross_has_in_win = False
                if cross_end_ms >= part_end_ms:
                    break
        elif state == "resting":
            if is_stop(ap):
                state = "crossing"
                cross_kind = "stop"
                cross_end_ms = t + 1_000
                cross_ap = ap
                cross_has_in_win = False
                if cross_end_ms >= part_end_ms:
                    break
            elif is_rest_fill(ap, b, g, rest_price):
                pending_fill = ("rest_60", rest_price, t)
            elif t == r_end_ms and (at_r_end_worst_ap is None or worse(ap, at_r_end_worst_ap)):
                at_r_end_worst_ap = ap

        last_ap = ap
        last_b = b
        if b == is_buy:
            last_exit_side_ap = ap
        if t < r_end_ms:
            last_before_r_end_ap = ap

    if pending_fill is not None:
        return finish(pending_fill[0], pending_fill[1], True, pending_fill[2], ahead)
    if state == "crossing" and cross_end_ms < part_end_ms and cross_has_in_win:
        return finish(cross_kind, cross_ap, False, cross_end_ms, ahead)
    if state == "resting" and at_r_end_worst_ap is not None and r_end_ms + 1_000 < part_end_ms:
        assert last_before_r_end_ap is not None
        xp = at_r_end_worst_ap if worse(at_r_end_worst_ap, last_before_r_end_ap) else last_before_r_end_ap
        return finish("ran_out_60", xp, False, r_end_ms + 1_000, ahead)
    if state == "before_g" and g_ms < part_end_ms and not is_stop(last_ap):
        state = "open"
    if state == "open" and h_ms < part_end_ms:
        f_h = _slow_funding(rt, price, f_times, f_rates, fill_ms, h_ms, order_price)
        ahead = _slow_result(is_buy, order_price, last_ap, False, f_h) > 0.0
    last_i = len(rt) - 1
    return finish("part_end", adj_p(last_i), False, rt[last_i], ahead)


def _gen_random_case(rng: np.random.Generator, archetype: int, is_buy: bool, use_mu: bool):
    """Build one randomized coarse-grid scenario in the long frame, then mirror for short."""
    s = int(rng.integers(0, 50))
    post_ms = 1_000 * s
    delay_ms = 1_000 if int(rng.integers(0, 2)) == 0 else 3_000
    active_ms = post_ms + delay_ms
    fill_ms = active_ms + int(rng.choice([0, 200, 500, 1_500]))
    g_ms = fill_ms + delay_ms
    h_ms = fill_ms + 3_600_000
    r_start_ms = h_ms + delay_ms
    r_end_ms = r_start_ms + 60_000
    d3_ms = fill_ms + 259_200_000
    mu = float(rng.uniform(-0.0003, 0.0003) / 3_600_000) if use_mu else None

    price_order = 100.00
    rest_s = 60
    target = 101.00
    stop = 99.50
    take_back: float | None = None
    part_end_ms = d3_ms + 86_400_000

    rows: list[tuple[int, int, float, bool, bool]] = []
    seq = 0

    def add(t: int, p: float, b: bool, g: bool = False) -> None:
        nonlocal seq
        rows.append((t, seq, round(p, 2), b, g))
        seq += 1

    # Always have valid pre-posting trades.
    add(post_ms - 500, 100.05, True)
    add(post_ms - 300, 100.00, False)

    # Funding times (at most 2 before H, plus random ones around boundaries).
    f_times: list[int] = []
    f_rates: list[float] = []
    if int(rng.integers(0, 2)) == 0:
        f_times.append(fill_ms + int(rng.choice([0, 1, 10_000, 1_800_000])))
        f_rates.append(float(rng.uniform(-0.0001, 0.0001)))
    if int(rng.integers(0, 2)) == 0:
        f_times.append(h_ms + int(rng.choice([-1, 0, 500, 50_000])))
        f_rates.append(float(rng.uniform(-0.0001, 0.0001)))
    f_pairs = sorted(zip(f_times, f_rates, strict=True))
    f_times = [p[0] for p in f_pairs]
    f_rates = [p[1] for p in f_pairs]

    if archetype == 0:  # refused
        if int(rng.integers(0, 2)) == 0:
            add(active_ms - int(rng.integers(1, 200)), 99.95, False)
        else:
            add(active_ms - int(rng.integers(1, 200)), 100.00, True)
        add(active_ms + 500, 99.95, False)
    elif archetype == 1:  # gap in rest
        if int(rng.integers(0, 2)) == 0:
            add(post_ms + int(rng.integers(0, delay_ms)), 100.05, True, True)
        else:
            add(active_ms + int(rng.integers(0, 10_000)), 99.95, False, True)
        add(active_ms + 20_000, 99.90, False)
    elif archetype == 2:  # taken_back
        price_order = 99.00
        rest_s = 900
        target = 101.00
        stop = 98.00
        take_back = 101.00
        reg = int(rng.integers(0, 3))
        if reg == 0:
            trig_t = post_ms + int(rng.integers(0, 3_000))
        elif reg == 1:
            trig_t = post_ms + int(rng.integers(rest_s * 1_000 - 3_000, rest_s * 1_000 + delay_ms))
        else:
            trig_t = post_ms + int(rng.integers(0, rest_s * 1_000))
        if trig_t > post_ms:
            for _k in range(int(rng.integers(0, 4))):
                t_pre = post_ms + int(rng.integers(0, trig_t - post_ms))
                if int(rng.integers(0, 2)) == 0:
                    add(t_pre, 101.00, bool(rng.integers(0, 2)))
                else:
                    add(t_pre, 99.00, bool(rng.integers(0, 2)) if t_pre >= active_ms else False)
        add(trig_t, 101.05, True)
        tb_end = (trig_t // 1_000 + 1) * 1_000 + delay_ms
        add(tb_end + int(rng.choice([-1, 0, 100])), 98.95, False)
    elif archetype == 3:  # ran_out
        for _k in range(int(rng.integers(2, 6))):
            t_k = active_ms + int(rng.integers(0, 60_000))
            choice = int(rng.integers(0, 3))
            if choice == 0:
                add(t_k, 100.00, False)
            elif choice == 1:
                add(t_k, 99.95, True)
            else:
                add(t_k, 100.05, False)
        add(active_ms + 60_001, 99.95, False)
    else:
        # Clean fill for all Exit archetypes.
        add(fill_ms, 99.95, False)
        if archetype == 4:  # stop_at_start
            t_s = fill_ms + int(rng.integers(0, delay_ms))
            add(t_s, 99.40, bool(rng.integers(0, 2)))
            add(g_ms + 300, 99.35, False)
            add(g_ms + 2_000, 99.30, False)
        elif archetype == 5:  # stop
            add(fill_ms + delay_ms // 2, 100.00, True)
            t_s = g_ms + int(rng.integers(0, 20_000))
            if int(rng.integers(0, 3)) == 0:
                # Same-ms target before stop (rule 14).
                add(t_s, 101.10, True)
            add(t_s, 99.30, bool(rng.integers(0, 2)), bool(rng.integers(0, 5) == 0))
            add(t_s + 500, 99.25, False)
            add(t_s + 2_000, 99.20, False)
        elif archetype == 6:  # target
            add(fill_ms + delay_ms // 2, 100.00, True)
            t_g = g_ms + int(rng.integers(0, 20_000))
            # Optional gap row and wrong-side touch before real target hit.
            add(t_g, 101.20, True, True)
            add(t_g + 100, 101.00, True)
            add(t_g + 200, 101.20, False)
            add(t_g + 500, 101.25, True)
            add(t_g + 500, 101.30, False)  # same-ms cluster, non-stop
        elif archetype == 7:  # rest_60
            add(h_ms - 2_000, 100.05, True)
            add(h_ms - 1_000, 100.00, False)
            t_r = r_start_ms + int(rng.integers(0, 60_000 + 1))
            add(t_r, 100.30, True, True)  # ignored gap row
            add(t_r, 100.30, True)
            add(t_r + 1_000, 100.20, False)
        elif archetype == 8:  # refused_60
            add(h_ms - 2_000, 100.05, True)
            add(h_ms - 1_000, 100.00, False)
            add(h_ms + delay_ms // 2, 100.25, True)
            add(r_start_ms + 500, 99.95, False)
            add(r_start_ms + 5_000, 99.90, False)
        elif archetype == 9:  # ran_out_60
            add(h_ms - 2_000, 100.15, True)
            add(h_ms - 1_000, 100.00, False)
            add(r_start_ms + 1_000, 100.00, False)
            add(r_start_ms + 30_000, 99.95, True)
            add(r_end_ms, 100.00, False)
            if int(rng.integers(0, 2)) == 0:
                add(r_end_ms + 500, 99.90, False)
            add(r_end_ms + 5_000, 99.85, False)
        elif archetype == 10:  # three_days (long thin tape)
            target = 108.00
            stop = 92.00
            add(h_ms - 5_000, 100.80, True)
            cur = 100.00
            for k in range(1, 25):
                t_k = h_ms + k * 10_000_000
                if t_k >= d3_ms:
                    break
                cur = min(102.00, max(98.00, cur + float(rng.choice([-0.25, 0.0, 0.25]))))
                add(t_k, cur, bool(rng.integers(0, 2)), bool(rng.integers(0, 10) == 0))
            add(d3_ms - 500, 100.20, False)
            if int(rng.integers(0, 2)) == 0:
                add(d3_ms + 400, 100.10, False)
            else:
                add(d3_ms + 10_000, 100.10, False)
        elif archetype == 11:  # part_end
            sub = int(rng.integers(0, 5))
            if sub == 0:  # filled by very last trade of part
                part_end_ms = fill_ms + 100
            elif sub == 1:  # before G
                add(fill_ms + delay_ms // 2, 100.10, True)
                part_end_ms = g_ms
            elif sub == 2:  # inside crossing window at stop
                add(g_ms + 500, 99.40, False)
                add(g_ms + 1_000, 99.35, False)
                part_end_ms = g_ms + 1_200
            elif sub == 3:  # resting minute
                add(h_ms - 2_000, 100.05, True)
                add(h_ms - 1_000, 100.00, False)
                add(r_start_ms + 1_000, 99.95, False)
                part_end_ms = r_start_ms + 5_000
            else:  # after H when ahead
                add(h_ms - 2_000, 100.80, True)
                add(h_ms + 10_000, 100.70, False)
                part_end_ms = h_ms + 20_000
        else:  # free
            key_times = (fill_ms, g_ms, h_ms, r_start_ms, r_end_ms, d3_ms)
            n_trades = int(rng.integers(5, 41))
            for _k in range(n_trades):
                t_f = int(rng.choice(key_times)) + int(rng.choice(FREE_OFFSETS))
                while t_f < fill_ms:
                    t_f = int(rng.choice(key_times)) + int(rng.choice(FREE_OFFSETS))
                if int(rng.integers(0, 5)) < 4:
                    p_f = round(99.80 + 0.05 * int(rng.integers(0, 13)), 2)
                else:
                    p_f = round(99.40 + 0.05 * int(rng.integers(0, 35)), 2)
                add(t_f, p_f, bool(rng.integers(0, 2)), bool(rng.integers(0, 10) == 0))
            if int(rng.integers(0, 2)) == 1:
                pe = int(rng.choice(key_times)) + int(rng.choice(FREE_OFFSETS))
                while pe <= fill_ms:
                    pe = int(rng.choice(key_times)) + int(rng.choice(FREE_OFFSETS))
                part_end_ms = pe
            n_fund = int(rng.integers(0, 4))
            f_set: set[int] = set()
            while len(f_set) < n_fund:
                f_set.add(int(rng.choice(key_times)) + int(rng.choice(FREE_OFFSETS)))
            f_times = sorted(f_set)
            f_rates = [float(rng.uniform(-0.0001, 0.0001)) for _ in f_times]

    rows.sort(key=lambda r: (r[0], r[1]))
    raw_rows: list[TradeRow] = [(t, p, b, g) for t, _seq, p, b, g in rows if t < part_end_ms]
    final_rows = raw_rows if is_buy else _mirror_trades(raw_rows)

    real_price = price_order if is_buy else 200.0 - price_order
    real_target = target if is_buy else 200.0 - target
    real_stop = stop if is_buy else 200.0 - stop
    real_tb = None if take_back is None else (take_back if is_buy else 200.0 - take_back)
    order = Order(
        is_buy=is_buy,
        s=s,
        price=real_price,
        rest_s=rest_s,
        target=real_target,
        stop=real_stop,
        take_back=real_tb,
    )
    return final_rows, part_end_ms, order, f_times, f_rates, mu, delay_ms


@pytest.mark.parametrize("slice_start", [4_096, 1, 3])
def test_slow_second_way_2000_random_orders(monkeypatch: pytest.MonkeyPatch, slice_start: int) -> None:
    monkeypatch.setattr(searchreplay, "SLICE_START", slice_start)
    rng = np.random.default_rng(68450)
    rest_counts: dict[bool, Counter[str]] = {True: Counter(), False: Counter()}
    exit_counts: dict[bool, Counter[str]] = {True: Counter(), False: Counter()}

    for is_buy in (True, False):
        archetypes = (
            [a for a in range(12) for _ in range(80)] + [int(x) for x in rng.integers(0, 12, size=40)] + [12] * 400
        )
        rng.shuffle(archetypes)
        mu_flags = [True] * 700 + [False] * 700
        rng.shuffle(mu_flags)
        for archetype, use_mu in zip(archetypes, mu_flags, strict=True):
            rows, part_end_ms, order, f_times, f_rates, mu, delay_ms = _gen_random_case(rng, archetype, is_buy, use_mu)
            tape = Tape(
                rt=np.array([r[0] for r in rows], dtype=np.int64),
                price=np.array([r[1] for r in rows], dtype=np.float64),
                buyer_crossed=np.array([r[2] for r in rows], dtype=np.bool_),
                gap=np.array([r[3] for r in rows], dtype=np.bool_),
                loaded_end_ms=part_end_ms,
                part_end_ms=part_end_ms,
            )
            funding = FundingHistory(
                times_ms=np.array(f_times, dtype=np.int64),
                rates=np.array(f_rates, dtype=np.float64),
            )
            mod_rest = rest(tape, order, delay_ms=delay_ms)
            slow_rest, slow_exit = _slow_replay(
                [r[0] for r in rows],
                [r[1] for r in rows],
                [r[2] for r in rows],
                [r[3] for r in rows],
                part_end_ms,
                is_buy=order.is_buy,
                s=order.s,
                order_price=order.price,
                rest_s=order.rest_s,
                target=order.target,
                stop=order.stop,
                take_back=order.take_back,
                f_times=f_times,
                f_rates=f_rates,
                mu=mu,
                delay_ms=delay_ms,
            )
            assert (mod_rest.kind, mod_rest.end_ms, mod_rest.index) == slow_rest
            rest_counts[is_buy][mod_rest.kind] += 1

            if mod_rest.kind == "filled":
                assert slow_exit is not None
                mod_exit = hold(tape, order, mod_rest, funding, mu=mu, delay_ms=delay_ms)
                s_kind, s_price, s_resting, s_end, s_fund, s_res, s_ahead = slow_exit
                assert mod_exit.kind == s_kind
                assert mod_exit.end_ms == s_end
                assert mod_exit.resting is s_resting
                assert mod_exit.ahead is s_ahead
                assert math.isclose(mod_exit.price, s_price, rel_tol=0.0, abs_tol=1e-12)
                assert math.isclose(mod_exit.funding_bp, s_fund, rel_tol=0.0, abs_tol=1e-6)
                assert math.isclose(mod_exit.result_bp, s_res, rel_tol=0.0, abs_tol=1e-6)
                exit_counts[is_buy][mod_exit.kind] += 1

    if slice_start == 4_096:
        for is_buy in (True, False):
            side = "long" if is_buy else "short"
            r_str = " ".join(f"{k}={rest_counts[is_buy][k]}" for k in REST_KINDS)
            e_str = " ".join(f"{k}={exit_counts[is_buy][k]}" for k in EXIT_KINDS)
            print(f"KINDS {side} {r_str} {e_str}")

    for is_buy in (True, False):
        side = "long" if is_buy else "short"
        for kind in REST_KINDS:
            assert rest_counts[is_buy][kind] >= 20, f"{side} Rest.{kind}: {rest_counts[is_buy][kind]}"
        for kind in EXIT_KINDS:
            assert exit_counts[is_buy][kind] >= 20, f"{side} Exit.{kind}: {exit_counts[is_buy][kind]}"


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_third_slice_taken_back_and_target(monkeypatch: pytest.MonkeyPatch, is_buy: bool) -> None:
    monkeypatch.setattr(searchreplay, "SLICE_START", 1)

    # With SLICE_START=1, slices from i0 are [i0, i0+1), [i0+1, i0+3), [i0+3, i0+7).
    # Trigger at offset 4 (idx=6) lies in the third slice [5, 9).
    tb_rows = BASE_TRADES_LONG + [
        (1_000, 100.00, False, False),
        (2_000, 100.50, True, False),
        (3_000, 101.00, True, False),
        (4_000, 99.00, False, False),
        (5_500, 101.05, True, False),
        (6_500, 99.50, False, False),
        (7_000, 98.95, False, False),
    ]
    tb_tape = _make_tape(tb_rows, is_buy=is_buy)
    assert rest(tb_tape, _laid_order(is_buy=is_buy)) == Rest(kind="taken_back", end_ms=7_000, index=-1)

    # Target at offset 4 (idx=7) after i0=3 lies in the third slice [6, 10).
    tgt_rows = BASE_TRADES_LONG + [
        FILL_LONG,
        (3_000, 100.10, True, False),
        (4_000, 100.50, False, False),
        (5_000, 101.00, True, False),
        (6_000, 101.05, False, False),
        (7_000, 101.01, True, False),
        (8_000, 100.80, False, False),
        (9_000, 100.90, True, False),
    ]
    order = _touch_order(is_buy=is_buy)
    tgt_tape = _make_tape(tgt_rows, is_buy=is_buy)
    tgt_rest = rest(tgt_tape, order)
    assert tgt_rest == Rest(kind="filled", end_ms=1_500, index=2)
    _assert_exit(
        hold(tgt_tape, order, tgt_rest, EMPTY_FUNDING),
        kind="target",
        price=101.00 if is_buy else 99.00,
        end_ms=7_000,
        expected_bp=95.9800 if is_buy else 96.0200,
        resting=True,
        ahead=None,
    )


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_b9_slice_start_one(monkeypatch: pytest.MonkeyPatch, is_buy: bool) -> None:
    monkeypatch.setattr(searchreplay, "SLICE_START", 1)
    order = _touch_order(is_buy=is_buy)
    tape = _make_tape(
        BASE_TRADES_LONG
        + [
            FILL_LONG,
            (3_600_000, 100.05, True, False),
            (3_601_000, 100.04, False, False),
            (3_610_000, 100.06, True, False),
        ],
        is_buy=is_buy,
    )
    r = rest(tape, order)
    assert r == Rest(kind="filled", end_ms=1_500, index=2)
    _assert_exit(
        hold(tape, order, r, EMPTY_FUNDING),
        kind="rest_60",
        price=100.05 if is_buy else 99.95,
        end_ms=3_610_000,
        expected_bp=0.9990 if is_buy else 1.0010,
        resting=True,
        ahead=False,
    )


def test_short_tape_never_gives_another_answer() -> None:
    rng = np.random.default_rng(68452)
    archetypes = [a for a in range(13) for _ in range(23)] + [int(rng.integers(0, 13))]
    sides = [True] * 150 + [False] * 150
    mu_flags = [True] * 150 + [False] * 150
    rng.shuffle(archetypes)
    rng.shuffle(sides)
    rng.shuffle(mu_flags)

    n_raised = 0
    n_same = 0
    for archetype, is_buy, use_mu in zip(archetypes, sides, mu_flags, strict=True):
        rows, part_end_ms, order, f_times, f_rates, mu, delay_ms = _gen_random_case(rng, archetype, is_buy, use_mu)
        rt_arr = np.array([r[0] for r in rows], dtype=np.int64)
        price_arr = np.array([r[1] for r in rows], dtype=np.float64)
        bc_arr = np.array([r[2] for r in rows], dtype=np.bool_)
        gap_arr = np.array([r[3] for r in rows], dtype=np.bool_)
        funding = FundingHistory(
            times_ms=np.array(f_times, dtype=np.int64),
            rates=np.array(f_rates, dtype=np.float64),
        )
        full_tape = Tape(
            rt=rt_arr,
            price=price_arr,
            buyer_crossed=bc_arr,
            gap=gap_arr,
            loaded_end_ms=part_end_ms,
            part_end_ms=part_end_ms,
        )
        full_rest = rest(full_tape, order, delay_ms=delay_ms)
        full_exit = (
            hold(full_tape, order, full_rest, funding, mu=mu, delay_ms=delay_ms) if full_rest.kind == "filled" else None
        )

        post_ms = 1_000 * order.s
        end_ref = full_exit.end_ms if full_exit is not None else full_rest.end_ms
        if int(rng.integers(0, 2)) == 0 and end_ref > post_ms + 1:
            c = int(rng.integers(post_ms + 1, end_ref + 1))
        else:
            lo = max(post_ms + 1, min(end_ref + 1, part_end_ms - 1))
            hi = min(part_end_ms, max(lo + 1, end_ref + 5_000))
            c = int(rng.integers(lo, hi))

        keep = rt_arr < c
        short_tape = Tape(
            rt=rt_arr[keep],
            price=price_arr[keep],
            buyer_crossed=bc_arr[keep],
            gap=gap_arr[keep],
            loaded_end_ms=c,
            part_end_ms=part_end_ms,
        )
        try:
            got_rest = rest(short_tape, order, delay_ms=delay_ms)
            assert got_rest == full_rest
            if got_rest.kind == "filled":
                assert full_exit is not None
                got_exit = hold(short_tape, order, got_rest, funding, mu=mu, delay_ms=delay_ms)
                assert got_exit == full_exit
        except TapeShortError:
            n_raised += 1
        else:
            n_same += 1

    assert n_raised >= 50, f"expected >= 50 TapeShortError, got {n_raised}"
    assert n_same >= 50, f"expected >= 50 matching answers, got {n_same}"


# ---------------------------------------------------------------------------
# D. Without the rise (mu) and month_mu
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_mu_zero_matches_none_exactly(is_buy: bool) -> None:
    order = _touch_order(is_buy=is_buy)
    fund = FundingHistory(times_ms=np.array([1_800_000], dtype=np.int64), rates=np.array([0.0001], dtype=np.float64))
    tape = _make_tape(
        BASE_TRADES_LONG
        + [
            FILL_LONG,
            (3_600_000, 100.05, True, False),
            (3_601_000, 100.04, False, False),
            (3_610_000, 100.06, True, False),
        ],
        is_buy=is_buy,
    )
    r = rest(tape, order)
    ex_none = hold(tape, order, r, fund, mu=None)
    ex_zero = hold(tape, order, r, fund, mu=0.0)
    assert ex_zero == ex_none


@pytest.mark.parametrize("is_buy", [True, False], ids=["long", "mirror"])
def test_mu_hand_case_with_funding(is_buy: bool) -> None:
    order = _touch_order(is_buy=is_buy)
    mu = 0.001 / 3_600_000 if is_buy else -0.001 / 3_600_000
    tape = _make_tape(
        BASE_TRADES_LONG + [FILL_LONG, (3_600_000, 100.10, False, False), (3_610_000, 100.15, True, False)],
        is_buy=is_buy,
    )
    r = rest(tape, order)
    assert r == Rest(kind="filled", end_ms=1_500, index=2)
    exp_x = 100.02 if is_buy else 99.98

    ex = hold(tape, order, r, EMPTY_FUNDING, mu=mu)
    assert math.isclose(ex.price, exp_x, rel_tol=0.0, abs_tol=1e-12)
    _assert_exit(
        ex,
        kind="rest_60",
        price=exp_x,
        end_ms=3_610_000,
        expected_bp=-2.0004 if is_buy else -1.9996,
        resting=True,
        ahead=False,
    )

    fund = FundingHistory(times_ms=np.array([3_600_500], dtype=np.int64), rates=np.array([0.0001], dtype=np.float64))
    ex_fund = hold(tape, order, r, fund, mu=mu)
    assert math.isclose(ex_fund.price, exp_x, rel_tol=0.0, abs_tol=1e-12)
    assert math.isclose(ex_fund.funding_bp, 1.0010 if is_buy else 0.9990, rel_tol=0.0, abs_tol=1e-4)
    _assert_exit(
        ex_fund,
        kind="rest_60",
        price=exp_x,
        end_ms=3_610_000,
        expected_bp=-3.0014 if is_buy else -1.0006,
        resting=True,
        ahead=False,
    )


def test_steady_rise_removed_leaves_costs_for_both_sides() -> None:
    # Steady rise of 50 bp/hour: real long hits target 100.40 before H and wins (+35.9920 bp).
    # With mu removed, adjusted prices stay flat at 100.00, so neither long nor short is ahead at H
    # and both leave with their costs (~-7.0 bp).
    mu = 0.0050 / 3_600_000
    fill_ms = 1_500
    times = [fill_ms + k * 60_000 for k in range(1, 62)]
    end_t = H_MS + 60_000 + 10_000
    end_p = float(100.00 * np.exp(mu * float(end_t - fill_ms)))
    rise_rows: list[TradeRow] = [
        (-500, 100.02, True, False),
        (-300, 100.00, False, False),
        (fill_ms, 99.99, False, False),
    ]
    for k, t in enumerate(times, start=1):
        p = float(100.00 * np.exp(mu * float(t - fill_ms)))
        # Keep buyer_crossed False during the resting minute so 1-ULP rounding cannot create a spurious fill.
        rise_rows.append((t, p, k < 60, False))
    rise_rows.append((end_t, end_p, False, False))
    tape = _make_tape(rise_rows, is_buy=True)

    long_order = Order(is_buy=True, s=0, price=100.00, rest_s=60, target=100.40, stop=99.50)
    r_long = rest(tape, long_order)
    assert r_long.kind == "filled"
    ex_plain = hold(tape, long_order, r_long, EMPTY_FUNDING, mu=None)
    assert ex_plain.kind == "target"
    assert ex_plain.result_bp > 35.0

    ex_flat_long = hold(tape, long_order, r_long, EMPTY_FUNDING, mu=mu)
    assert ex_flat_long.ahead is False
    assert math.isclose(ex_flat_long.result_bp, -7.0, rel_tol=0.0, abs_tol=1e-4)

    # Short on the same rising tape: post entry at 100.00, fill at (1,500, 100.01 B), same rise after F.
    short_rows: list[TradeRow] = [
        (-500, 99.98, False, False),
        (-300, 100.00, True, False),
        (fill_ms, 100.01, True, False),
    ]
    for k, t in enumerate(times, start=1):
        p = float(100.00 * np.exp(mu * float(t - fill_ms)))
        short_rows.append((t, p, k >= 60, False))
    short_rows.append((end_t, end_p, True, False))
    short_tape = _make_tape(short_rows, is_buy=True)
    short_order = Order(is_buy=False, s=0, price=100.00, rest_s=60, target=99.60, stop=101.00)
    r_short = rest(short_tape, short_order)
    assert r_short.kind == "filled"
    ex_flat_short = hold(short_tape, short_order, r_short, EMPTY_FUNDING, mu=mu)
    assert ex_flat_short.ahead is False
    assert math.isclose(ex_flat_short.result_bp, -7.0, rel_tol=0.0, abs_tol=1e-4)


def test_month_mu_hand_value_and_refusals() -> None:
    # 672 hours: 336 hours of +1% followed by 336 hours of -0.5%.
    # Mean hourly simple return = (0.01 - 0.005) / 2 = 0.0025; divided by 3,600,000 ms.
    hourly = [100.0]
    for k in range(672):
        mult = 1.01 if k < 336 else 0.995
        hourly.append(hourly[-1] * mult)
    expected = 0.0025 / 3_600_000.0
    got = month_mu(np.array(hourly, dtype=np.float64))
    assert math.isclose(got, expected, rel_tol=1e-12, abs_tol=1e-18)

    # 744 hours (745 prices) is accepted.
    assert month_mu(np.full(745, 100.0, dtype=np.float64)) == 0.0

    # Refusals: too few hours, too many hours, zero, negative, NaN, inf.
    with pytest.raises(ValueError):
        month_mu(np.full(672, 100.0, dtype=np.float64))  # 671 hours
    with pytest.raises(ValueError):
        month_mu(np.full(746, 100.0, dtype=np.float64))  # 745 hours
    bad_zero = np.full(673, 100.0, dtype=np.float64)
    bad_zero[10] = 0.0
    with pytest.raises(ValueError):
        month_mu(bad_zero)
    bad_neg = np.full(673, 100.0, dtype=np.float64)
    bad_neg[10] = -1.0
    with pytest.raises(ValueError):
        month_mu(bad_neg)
    bad_nan = np.full(673, 100.0, dtype=np.float64)
    bad_nan[10] = float("nan")
    with pytest.raises(ValueError):
        month_mu(bad_nan)
    bad_inf = np.full(673, 100.0, dtype=np.float64)
    bad_inf[10] = float("inf")
    with pytest.raises(ValueError):
        month_mu(bad_inf)


# ---------------------------------------------------------------------------
# E. Directionless random walk (20,000 orders at the touch)
# ---------------------------------------------------------------------------


def test_result_bp_direct() -> None:
    # Long resting: 10000*(101-100)/100 - 2 - 2*101/100 - 1.5 = 100 - 2 - 2.02 - 1.5 = 94.48.
    assert math.isclose(result_bp(True, 100.0, 101.0, True, 1.5), 94.48, rel_tol=0.0, abs_tol=1e-9)
    # Short resting: 10000*(100-99)/100 - 2 - 2*99/100 + 1.5 = 100 - 2 - 1.98 + 1.5 = 97.52.
    assert math.isclose(result_bp(False, 100.0, 99.0, True, 1.5), 97.52, rel_tol=0.0, abs_tol=1e-9)
    # Long crossing with default 5 bp vs 6 bp: 10000*(99.5-100)/100 - 2 - f*99.5/100.
    assert math.isclose(result_bp(True, 100.0, 99.5, False, 0.0), -56.975, rel_tol=0.0, abs_tol=1e-9)
    assert math.isclose(result_bp(True, 100.0, 99.5, False, 0.0, cross_fee_bp=6.0), -57.97, rel_tol=0.0, abs_tol=1e-9)


def test_random_walk_20000_orders_no_positive_bias() -> None:
    # What this can show: catches a systematic upward bias in replay logic (for example, side-sign bugs,
    # filling at a better price than the order, look-ahead in target/stop order, or crossing exits taking
    # the best price instead of the worst).
    # What this cannot show: cannot tell a zero-edge replay apart from a negatively biased one (on a discrete
    # random walk, resting fills strictly beyond the order price induce adverse selection and the 1-second
    # worst-price crossing exit adds a further downward shift), cannot verify exact fee, funding, ms-boundary,
    # mu, or take_back rules, and says nothing about real market order flow or spread dynamics.
    rng = np.random.default_rng(68451)
    n_orders = 20_000
    n_steps = 100
    rt_post = np.arange(1, n_steps + 1, dtype=np.int64) * 1_000
    rt_all = np.concatenate([np.array([-500, -300], dtype=np.int64), rt_post])
    gap_all = np.zeros(n_steps + 2, dtype=np.bool_)
    part_end = (n_steps + 1) * 1_000

    buy_order = Order(is_buy=True, s=0, price=100.00, rest_s=60, target=100.40, stop=99.60)
    sell_order = Order(is_buy=False, s=0, price=100.00, rest_s=60, target=99.60, stop=100.40)

    gross_results: list[float] = []
    for i in range(n_orders):
        is_buy = (i % 2) == 0
        steps = rng.choice((-0.10, 0.10), size=n_steps)
        walk = 100.00 + np.cumsum(steps)
        bc_post = rng.integers(0, 2, size=n_steps, dtype=np.bool_)
        if is_buy:
            prices = np.concatenate([np.array([100.05, 100.00], dtype=np.float64), walk])
            bc = np.concatenate([np.array([True, False], dtype=np.bool_), bc_post])
            order = buy_order
        else:
            prices = np.concatenate([np.array([99.95, 100.00], dtype=np.float64), walk])
            bc = np.concatenate([np.array([False, True], dtype=np.bool_), bc_post])
            order = sell_order
        tape = Tape(
            rt=rt_all,
            price=prices,
            buyer_crossed=bc,
            gap=gap_all,
            loaded_end_ms=part_end,
            part_end_ms=part_end,
        )
        r = rest(tape, order)
        if r.kind != "filled":
            continue
        ex = hold(tape, order, r, EMPTY_FUNDING)
        if is_buy:
            gross_results.append(10_000.0 * (ex.price - order.price) / order.price)
        else:
            gross_results.append(10_000.0 * (order.price - ex.price) / order.price)

    arr = np.array(gross_results, dtype=np.float64)
    assert arr.shape[0] >= 5_000
    mean_bp = float(np.mean(arr))
    se_bp = float(np.std(arr, ddof=1) / math.sqrt(arr.shape[0]))
    assert se_bp > 0.0
    assert mean_bp <= 3.0 * se_bp
