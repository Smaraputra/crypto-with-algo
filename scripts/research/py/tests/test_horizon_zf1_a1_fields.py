"""Tests of the helpers that Part A1a added to horizon.zf1.fields (rule 3 items 2 to 4), on hand-made arrays."""

from __future__ import annotations

import math

import numpy as np
import pytest

from horizon.zf1 import fields

ACCOUNT = 9_000_000_000_000  # the form of the account ids in the fixtures of this part


def test_side_sign_is_plus_one_where_the_maker_asks() -> None:
    sign = fields.side_sign(np.array([True, False, True, True, False]))
    assert sign.dtype == np.int8
    assert sign.tolist() == [1, -1, 1, 1, -1]
    assert fields.side_sign(np.array([], dtype=bool)).tolist() == []


def test_maker_taker_picks_the_ask_account_as_maker_when_the_maker_asks() -> None:
    is_ask = np.array([True, False, True])
    ask = np.array([ACCOUNT + 1, ACCOUNT + 2, ACCOUNT + 3], dtype=np.int64)
    bid = np.array([ACCOUNT + 11, ACCOUNT + 12, ACCOUNT + 13], dtype=np.int64)
    maker, taker = fields.maker_taker(is_ask, ask, bid)
    assert maker.dtype == np.int64 and taker.dtype == np.int64
    assert maker.tolist() == [ACCOUNT + 1, ACCOUNT + 12, ACCOUNT + 3]
    assert taker.tolist() == [ACCOUNT + 11, ACCOUNT + 2, ACCOUNT + 13]


def test_taker_order_takes_the_bid_order_when_the_maker_asks_and_nulls_follow_the_column_used() -> None:
    is_ask = np.array([True, False, True, False, True, False])
    ask_id = np.array([1, 2, 3, 4, 9, 11], dtype=np.int64)
    bid_id = np.array([5, 6, 7, 8, 10, 12], dtype=np.int64)
    ask_null = np.array([False, True, False, False, True, False])
    bid_null = np.array([True, False, False, False, False, True])
    order, null = fields.taker_order(is_ask, ask_id, bid_id, ask_null, bid_null)
    assert order.dtype == np.int64 and null.dtype == bool
    # row 0: maker asks, taker order is the bid order 5, whose column is null
    # row 1: maker bids, taker order is the ask order 2, whose column is null
    # rows 2 and 3: nothing null
    # row 4: the ask column is null but the bid column (10) is the one used, so the order is present
    # row 5: the bid column is null but the ask column (11) is the one used, so the order is present
    assert order.tolist() == [5, 2, 7, 4, 10, 11]
    assert null.tolist() == [True, True, False, False, False, False]


def test_bps_against_hand_values() -> None:
    assert fields.bps(np.array([1.0]), np.array([1.0])).tolist() == [0.0]
    assert fields.bps(np.array([2.0]), np.array([1.0])).tolist() == pytest.approx([10_000 * math.log(2)])
    assert fields.bps(np.array([1.0]), np.array([2.0])).tolist() == pytest.approx([-10_000 * math.log(2)])
    got = fields.bps(np.array([110, 100, 5_000_000_000]), np.array([100, 100, 1_000_000_000]))
    assert got.dtype == np.float64
    assert got.tolist() == pytest.approx([10_000 * math.log(1.1), 0.0, 10_000 * math.log(5)])
    # one basis point is a ratio of 1.0001 (to the precision of the logarithm)
    assert float(fields.bps(np.array([1.0001]), np.array([1.0]))[0]) == pytest.approx(0.99995, abs=1e-5)


@pytest.mark.parametrize("bad", [0.0, -5.5, math.nan, math.inf, -math.inf])
def test_bps_refuses_a_value_that_is_not_finite_and_above_zero_in_either_argument(bad: float) -> None:
    good = np.array([123456.789])
    for args in ((np.array([bad]), good), (good, np.array([bad]))):
        with pytest.raises(ValueError, match="finite and above zero") as info:
            fields.bps(*args)
        text = str(info.value)
        assert "123456" not in text and "5.5" not in text and "nan" not in text.lower()


def test_each_helper_refuses_arrays_of_unequal_length_with_no_value_in_the_text() -> None:
    two = np.array([ACCOUNT + 1, ACCOUNT + 2], dtype=np.int64)
    three = np.array([ACCOUNT + 1, ACCOUNT + 2, ACCOUNT + 3], dtype=np.int64)
    flags2 = np.array([True, False])
    flags3 = np.array([True, False, True])
    calls = (
        lambda: fields.maker_taker(flags3, two, three),
        lambda: fields.maker_taker(flags2, three, three),
        lambda: fields.taker_order(flags2, two, two, flags2, flags3),
        lambda: fields.taker_order(flags2, three, two, flags2, flags2),
        lambda: fields.bps(np.array([1.0, 2.0]), np.array([1.0])),
    )
    for call in calls:
        with pytest.raises(ValueError, match="same length") as info:
            call()
        assert str(ACCOUNT) not in str(info.value) and "9000000000" not in str(info.value)
