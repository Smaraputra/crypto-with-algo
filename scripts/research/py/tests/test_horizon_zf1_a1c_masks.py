"""Tests of horizon.zf1.accumulate, Part A1c, part 4: the fields of a `UnitMask`, one by one and together.

Every test counts the units a level spec keeps (`kept_units`: the defined and undefined units of its one slot), so a
unit needs no reference to be counted. The unit prints are all of class Z as makers (leg M) or of the taker class the
test names (leg T). Half-open ranges: a unit at the first microsecond of a range is in, one at its last microsecond is
in, one at the `hi` of the range is out. No test could be run where this file was written: the lead runs them.
"""

from __future__ import annotations

import datetime as dt
import math
from pathlib import Path
from typing import Any

import numpy as np

from horizon.zf1 import accumulate, estimate, fields
from tests.test_horizon_zf1_a1_skeleton_support import ACCOUNT, day_number, micros
from tests.test_horizon_zf1_a1b_support import D1, FEE_ADV, FEE_OTHER, FEE_P, FEE_PLUS, FEE_Z, W1, B, S, Scenario, fill
from tests.test_horizon_zf1_a1c_support import AmountBook, kept_units, run_with, spec

Z, P, PLUS, ADV, OTHER = fields.Z, fields.P, fields.PLUS, fields.ADV, fields.OTHER
LEVEL = estimate.KIND_LEVEL
JAN30, JAN31, FEB1 = dt.date(2025, 1, 30), dt.date(2025, 1, 31), dt.date(2025, 2, 1)
WEEK = day_number(dt.date(2025, 1, 27))  # the Monday of all three days
PRICE = 10_000


def mask(**given: Any) -> accumulate.UnitMask:
    return accumulate.UnitMask(**given)


def m_level(name: str, kept: accumulate.UnitMask, classes: tuple[int, ...] = (Z,)) -> accumulate.ViewSpec:
    return spec(name, "M", kind=LEVEL, classes=classes, mask=kept)


def t_level(name: str, kept: accumulate.UnitMask, classes: tuple[int, ...] = (P,)) -> accumulate.ViewSpec:
    return spec(name, "T", kind=LEVEL, classes=classes, mask=kept)


def counts(
    scenario: Scenario, eligible: dict[tuple[int, int], float], specs: list[accumulate.ViewSpec]
) -> dict[str, int]:
    result = run_with(scenario, eligible, AmountBook(scenario.prices), specs=specs)
    return {s.name: kept_units(result, s.name) for s in specs}


def test_markets_and_half_open_x_ranges_and_exclusions_on_leg_m(tmp_path: Path) -> None:
    last_jan30, first_jan31 = micros(JAN31) - 1, micros(JAN31)
    last_jan31, first_feb1 = micros(FEB1) - 1, micros(FEB1)
    units = [  # (id, day of the file, clock): market 1 first, two of market 2 after
        (1, JAN30, micros(JAN30, 12)),
        (2, JAN30, last_jan30),
        (3, JAN31, first_jan31),
        (4, JAN31, micros(JAN31, 12)),
        (5, JAN31, last_jan31),
        (6, FEB1, first_feb1),
        (7, FEB1, micros(FEB1, 12)),
    ]
    fills = [fill(day, id_, x, PRICE, side=1, maker_fee=FEE_Z) for id_, day, x in units]
    fills += [fill(JAN30, 21, micros(JAN30, 12, 0, 1), PRICE, market=2, side=1, maker_fee=FEE_Z)]
    fills += [fill(JAN30, 22, micros(JAN30, 12, 0, 2), PRICE, market=2, side=1, maker_fee=FEE_Z)]
    scenario = Scenario(tmp_path, fills)
    january = ((micros(dt.date(2025, 1, 1)), micros(FEB1)),)
    february = ((micros(FEB1), micros(dt.date(2025, 3, 1))),)
    day31 = ((micros(JAN31), micros(FEB1)),)
    one = frozenset({1})
    specs = [
        m_level("none", mask()),
        m_level("market_one", mask(markets=one)),
        m_level("market_two", mask(markets=frozenset({2}))),
        m_level("both_markets", mask(markets=frozenset({1, 2}))),
        m_level("no_market", mask(markets=frozenset())),
        m_level("january", mask(markets=one, x_ranges=january)),
        m_level("february", mask(markets=one, x_ranges=february)),
        m_level("january_all", mask(x_ranges=january)),
        m_level("no_range", mask(x_ranges=())),
        m_level("two_ranges", mask(markets=one, x_ranges=(january[0], february[0]))),
        m_level("without_day31", mask(markets=one, x_excluded=day31)),
        m_level("january_without_day31", mask(markets=one, x_ranges=january, x_excluded=day31)),
    ]
    got = counts(scenario, {(1, WEEK): 1.0, (2, WEEK): 1.0}, specs)
    assert got == {
        "none": 9,
        "market_one": 7,
        "market_two": 2,
        "both_markets": 9,
        "no_market": 0,
        "january": 5,  # ids 1 to 5: the last microsecond of January is in, the first of February is out
        "february": 2,  # ids 6 and 7: the first microsecond of February is in
        "january_all": 7,
        "no_range": 0,  # an empty tuple of ranges keeps nothing
        "two_ranges": 7,
        "without_day31": 4,  # ids 1, 2, 6, 7: both ends of the excluded day are out, its next microsecond is in
        "january_without_day31": 2,
    }


def test_the_counter_class_of_a_leg_m_unit(tmp_path: Path) -> None:
    takers = [FEE_P, FEE_P, FEE_PLUS, FEE_OTHER, FEE_Z, FEE_ADV]
    fills = [fill(D1, k + 1, B + k * S, PRICE, side=1, maker_fee=FEE_Z, taker_fee=fee) for k, fee in enumerate(takers)]
    scenario = Scenario(tmp_path, fills)
    specs = [
        m_level("all", mask()),
        m_level("every_class", mask(counter_classes=frozenset({Z, P, PLUS, ADV, OTHER}))),
        m_level("p_plus", mask(counter_classes=frozenset({P, PLUS}))),
        m_level("other", mask(counter_classes=frozenset({OTHER}))),
        m_level("z", mask(counter_classes=frozenset({Z}))),
        m_level("adv", mask(counter_classes=frozenset({ADV}))),
        m_level("none", mask(counter_classes=frozenset())),
    ]
    got = counts(scenario, {(1, W1): 1.0}, specs)
    assert got == {"all": 6, "every_class": 6, "p_plus": 3, "other": 1, "z": 1, "adv": 1, "none": 0}


def test_the_usd_band_is_half_open_and_a_unit_without_weight_is_in_no_band_and_is_counted(tmp_path: Path) -> None:
    amounts = [0.0, 1.0, 999.99, 1_000.0, 5_000.0, 9_999.99, 10_000.0]
    fills = [fill(D1, k + 1, B + k * S, PRICE, side=1, maker_fee=FEE_Z) for k in range(8)]
    scenario = Scenario(tmp_path, fills)
    book = AmountBook(
        scenario.prices, amounts={(1, k + 1): amount for k, amount in enumerate(amounts)}, nulls={(1, 8): 55.0}
    )
    specs = [
        m_level("all", mask()),
        m_level("mid", mask(usd_band=(1_000.0, 10_000.0))),
        m_level("low", mask(usd_band=(0.0, 1_000.0))),
        m_level("high", mask(usd_band=(10_000.0, math.inf))),
        m_level("integers", mask(usd_band=(1, 2))),
    ]
    result = run_with(scenario, {(1, W1): 1.0}, book, specs=specs)
    assert result.views is not None
    kept = {s.name: kept_units(result, s.name) for s in specs}
    # the amounts 0 and the null have no weight: they are in no band, and they are the two `no_usd` of every spec
    assert kept == {"all": 8, "mid": 3, "low": 2, "high": 1, "integers": 1}
    for s in specs:
        assert (result.views[s.name].no_usd, result.views[s.name].usd_not_finite) == (2, 0), s.name


def test_excluded_account_codes_by_class_on_both_legs(tmp_path: Path) -> None:
    accounts = np.array([ACCOUNT + 1, ACCOUNT + 2, ACCOUNT + 3], dtype=np.int64)  # codes 0, 1, 2
    rows = [  # (maker account, maker fee, taker account, taker fee)
        (1, FEE_Z, 2, FEE_P),
        (1, FEE_Z, 3, FEE_Z),
        (2, FEE_Z, 3, FEE_P),
        (2, FEE_P, 1, FEE_PLUS),
        (3, FEE_Z, 1, FEE_P),
        (3, FEE_P, 2, FEE_Z),
    ]
    fills = [
        fill(D1, k + 1, B + k * S, PRICE, side=1, maker=maker, maker_fee=mfee, taker=taker, taker_fee=tfee)
        for k, (maker, mfee, taker, tfee) in enumerate(rows)
    ]
    scenario = Scenario(tmp_path, fills, account_index=accounts)
    # leg M: the Z makers are ids 1, 2, 3 and 5, of the codes 0, 0, 1 and 2. Leg T: the P takers are ids 1, 3 and 5, of
    # the codes 1, 2 and 0.
    specs = [
        m_level("m_all", mask()),
        m_level("m_code0", mask(excluded_codes={Z: frozenset({0})})),
        m_level("m_code12", mask(excluded_codes={Z: frozenset({1, 2})})),
        m_level("m_other_class", mask(excluded_codes={P: frozenset({0, 1, 2})})),
        m_level("m_empty_set", mask(excluded_codes={Z: frozenset()})),
        m_level("m_both", mask(excluded_codes={Z: frozenset({0}), P: frozenset({0})})),
        t_level("t_all", mask()),
        t_level("t_code1", mask(excluded_codes={P: frozenset({1})})),
        t_level("t_other_class", mask(excluded_codes={Z: frozenset({0, 1, 2})})),
        t_level("t_all_codes", mask(excluded_codes={P: frozenset({0, 1, 2})})),
    ]
    got = counts(scenario, {(1, W1): 1.0}, specs)
    assert got == {
        "m_all": 4,
        "m_code0": 2,
        "m_code12": 2,
        "m_other_class": 4,
        "m_empty_set": 4,
        "m_both": 2,
        "t_all": 3,
        "t_code1": 2,
        "t_other_class": 3,
        "t_all_codes": 0,
    }
