"""Tests of horizon.zf1.accumulate, Part A1c, part 3: the USD weight (rule 10 (a)) and the USD bands, by hand.

The USD cell: `u` is a class's USD sum in the cell, `t` the sum of amount times value over its units, `d = t_a / u_a -
t_b / u_b` and `w = u_a / (u_a + u_b) x u_b`. A unit whose amount is null, not finite or not above zero weighs 0, falls
in no band and is counted in `no_usd` (and in `usd_not_finite` when no print of it is null and its amount is not
finite). The values come from the independent formulas of the A1b support (`g_value`, `m_value`). The taker events are
those of `t_event` of the A1c support: their references give the mid 10,011 at the 300 ms hold and 10,016 at the 140 ms
hold. No test could be run where this file was written: the lead runs them.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from horizon.zf1 import accumulate, fields
from tests.test_horizon_zf1_a1_skeleton_support import micros
from tests.test_horizon_zf1_a1b_support import (
    D1,
    D2,
    FEE_P,
    FEE_Z,
    W1,
    B,
    S,
    Scenario,
    block,
    fill,
    g_value,
    m_value,
)
from tests.test_horizon_zf1_a1c_support import APPROX, AmountBook, Ids, run_with, spec, t_event, view_row

ELIGIBLE = {(1, W1): 1.0}
Z, P = fields.Z, fields.P
USD = accumulate.WEIGHT_USD
MID_Z, MID_P = 10_011.0, 10_016.0  # the mids at the 300 ms and the 140 ms hold of every `t_event`


def usd_spec(name: str, leg: str = "T", *, band: tuple[float, float] | None = None) -> accumulate.ViewSpec:
    mask = accumulate.UnitMask(usd_band=band)
    return spec(name, leg, classes=(Z, P), weight=USD, mask=mask)


def test_usd_cell_values_is_the_formula_of_rule_10_a_and_returns_what_is_not_finite_as_it_is() -> None:
    d, w = accumulate.usd_cell_values(
        np.array([8_000.0]), np.array([24_000.0]), np.array([3_000.0]), np.array([6_000.0])
    )
    assert d.tolist() == [1.0]  # 24,000 / 8,000 - 6,000 / 3,000
    assert w.tolist() == pytest.approx([8_000.0 / 11_000.0 * 3_000.0], **APPROX)
    # two finite amounts whose sum overflows: the weight is 0, and nothing is raised
    d, w = accumulate.usd_cell_values(np.array([1.7e308]), np.array([1.0]), np.array([1.7e308]), np.array([1.0]))
    assert w.tolist() == [0.0] and math.isfinite(d[0])
    d, w = accumulate.usd_cell_values(np.array([math.inf]), np.array([1.0]), np.array([1.0]), np.array([1.0]))
    assert not math.isfinite(w[0])


def test_leg_t_usd_cell_by_hand_and_the_fill_weighted_cells_beside_it(tmp_path: Path) -> None:
    ids = Ids()
    fills, amounts, nulls = [], {}, {}
    # (seconds after B, class fee, side, price, amount or None for null): minute 0 holds two Z events and one P event,
    # minute 1 a Z event of amount 0 and a P event, minute 2 a Z event of null amount (stored 7,000) and a P event
    plan = [
        (10, FEE_Z, 1, 10_030, 2_000.0),
        (20, FEE_Z, 1, 10_020, 6_000.0),
        (30, FEE_P, -1, 10_005, 3_000.0),
        (70, FEE_Z, 1, 10_025, 0.0),
        (80, FEE_P, -1, 10_010, 5_000.0),
        (130, FEE_Z, 1, 10_015, None),
        (140, FEE_P, -1, 10_009, 4_000.0),
    ]
    values = []
    for seconds, fee, side, price, amount in plan:
        made, event = t_event(ids, D1, B + seconds * S, price=price, side=side, fee=fee)
        fills += made
        if amount is None:
            nulls[(1, event[0])] = 7_000.0
        else:
            amounts[(1, event[0])] = amount
        mid = MID_Z if fee == FEE_Z else MID_P
        values.append(g_value(side, price, mid))
    scenario = Scenario(tmp_path, fills)
    book = AmountBook(scenario.prices, amounts=amounts, nulls=nulls)
    result = run_with(scenario, ELIGIBLE, book, specs=[usd_spec("usd"), spec("fill", classes=(Z, P))])
    gz1, gz2, gp1, gz3, gp2, gz4, gp3 = values
    assert min(abs(gz1 + gz2 - 2 * gp1), abs(gz3 - gp2), abs(gz4 - gp3)) >= 1
    # the fill-weighted view: three cells
    row = view_row(result, "fill", W1, 1)
    assert row["cells"] == 3
    expected_w = [2 * 1 / 3, 0.5, 0.5]
    expected_d = [(gz1 + gz2) / 2 - gp1, gz3 - gp2, gz4 - gp3]
    assert row["sum_w"] == pytest.approx(sum(expected_w), **APPROX)
    assert row["sum_wd"] == pytest.approx(sum(w * d for w, d in zip(expected_w, expected_d, strict=True)), **APPROX)
    # the USD view: one cell (minute 0), the weight-0 units of the other two minutes are counted and enter no cell
    u_a, u_b = 2_000.0 + 6_000.0, 3_000.0
    d = (2_000.0 * gz1 + 6_000.0 * gz2) / u_a - (3_000.0 * gp1) / u_b
    w = u_a / (u_a + u_b) * u_b
    row = view_row(result, "usd", W1, 1)
    assert row["cells"] == 1
    assert row["sum_w"] == pytest.approx(w, **APPROX)
    assert row["sum_wd"] == pytest.approx(w * d, **APPROX)
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (4, 3, 0, 0)
    assert row["sum_clip_a"] == pytest.approx(gz1 + gz2 + gz3 + gz4, **APPROX)  # every defined unit, weight 0 included
    assert row["sum_clip_b"] == pytest.approx(gp1 + gp2 + gp3, **APPROX)
    assert result.views is not None
    assert (result.views["usd"].no_usd, result.views["usd"].usd_not_finite) == (2, 0)


def test_leg_t_event_amount_is_the_sum_of_its_prints_and_a_null_or_infinite_print_leaves_the_event_without_weight(
    tmp_path: Path,
) -> None:
    ids = Ids()
    fills, amounts, nulls = [], {}, {}
    plan = [  # (seconds, class fee, side, price, prints)
        (5, FEE_Z, 1, 10_030, 3),
        (15, FEE_Z, 1, 10_030, 2),
        (25, FEE_Z, 1, 10_030, 2),
        (35, FEE_Z, 1, 10_030, 2),
        (45, FEE_Z, 1, 10_030, 1),
        (55, FEE_P, -1, 10_005, 1),
    ]
    events = []
    for seconds, fee, side, price, prints in plan:
        made, event = t_event(ids, D1, B + seconds * S, price=price, side=side, fee=fee, prints=prints)
        fills += made
        events.append(event)
    e1, e2, e3, e4, e5, e6 = events
    amounts.update({(1, e1[0]): 1_000.0, (1, e1[1]): 2_000.0, (1, e1[2]): 3_000.0})  # 6,000
    amounts[(1, e2[0])] = 5_000.0
    nulls[(1, e2[1])] = 10.0  # a null print: no weight, whatever else the event holds
    amounts.update({(1, e3[0]): 4_000.0, (1, e3[1]): math.inf})  # an infinite print: no weight, not finite
    nulls[(1, e4[0])] = 10.0
    amounts[(1, e4[1])] = math.inf  # a null print and an infinite print: no weight, not counted as not finite
    nulls[(1, e5[0])] = math.nan  # a lone null print with NaN under the flag
    amounts[(1, e6[0])] = 4_000.0
    scenario = Scenario(tmp_path, fills)
    book = AmountBook(scenario.prices, amounts=amounts, nulls=nulls)
    specs = [usd_spec("all"), usd_spec("band", band=(3_999.0, 6_001.0)), usd_spec("narrow", band=(5_999.0, 6_001.0))]
    result = run_with(scenario, ELIGIBLE, book, specs=specs)
    assert result.views is not None
    gz, gp = g_value(1, 10_030, MID_Z), g_value(-1, 10_005, MID_P)
    assert abs(gz - gp) >= 1
    row = view_row(result, "all", W1, 1)
    assert (row["n_def_a"], row["n_def_b"]) == (5, 1)
    assert row["cells"] == 1
    assert row["sum_w"] == pytest.approx(6_000.0 / 10_000.0 * 4_000.0, **APPROX)  # 2,400
    assert row["sum_wd"] == pytest.approx(2_400.0 * (gz - gp), **APPROX)
    assert row["sum_clip_a"] == pytest.approx(5 * gz, **APPROX)
    assert (result.views["all"].no_usd, result.views["all"].usd_not_finite) == (4, 1)
    # the band keeps the two events whose weight is in it, and the counts are those before the band
    row = view_row(result, "band", W1, 1)
    assert (row["n_def_a"], row["n_def_b"], row["cells"]) == (1, 1, 1)
    assert row["sum_w"] == pytest.approx(2_400.0, **APPROX)
    assert (result.views["band"].no_usd, result.views["band"].usd_not_finite) == (4, 1)
    # a band that holds the Z event only has no cell, and the P event is not kept
    row = view_row(result, "narrow", W1, 1)
    assert (row["n_def_a"], row["n_def_b"], row["cells"]) == (1, 0, 0)
    assert (row["sum_w"], row["sum_wd"]) == (0.0, 0.0)
    assert (result.views["narrow"].no_usd, result.views["narrow"].usd_not_finite) == (4, 1)


def test_leg_m_amounts_that_are_not_finite_are_counted_and_never_summed(tmp_path: Path) -> None:
    # seven units of one minute with the references 10,010 and 10,014 (mid 10,012 at +1 s): six of class Z (ids 1 to 6)
    # at 10,020 and one of class P (id 7) at 10,002
    units = [(i, 5 * (i - 1), 1, FEE_Z, 10_020) for i in range(1, 7)] + [(7, 30, -1, FEE_P, 10_002)]
    scenario = Scenario(tmp_path, block(D1, B, ref_id=100, a=10_010, b=10_014, units=units))
    amounts = {(1, 1): math.inf, (1, 2): -math.inf, (1, 3): math.nan, (1, 5): 2_500.0, (1, 7): 1_000.0}
    nulls = {(1, 4): 123.0, (1, 6): math.nan}
    book = AmountBook(scenario.prices, amounts=amounts, nulls=nulls)
    specs = [
        usd_spec("all", "M"),
        usd_spec("wide", "M", band=(1.0, math.inf)),
        usd_spec("low", "M", band=(0.0, 1_000.0)),
    ]
    result = run_with(scenario, ELIGIBLE, book, specs=specs)
    assert result.views is not None
    m_z, m_p = m_value(1, 10_012, 10_020), m_value(-1, 10_012, 10_002)
    assert abs(m_z - m_p) >= 1
    row = view_row(result, "all", W1, 1)
    assert (row["n_def_a"], row["n_def_b"], row["cells"]) == (6, 1, 1)
    assert row["sum_w"] == pytest.approx(2_500.0 / 3_500.0 * 1_000.0, **APPROX)
    assert row["sum_wd"] == pytest.approx(2_500.0 / 3_500.0 * 1_000.0 * (m_z - m_p), **APPROX)
    assert row["sum_clip_a"] == pytest.approx(6 * m_z, **APPROX)
    for name in ("all", "wide", "low"):
        # five units have no weight (+inf, -inf, NaN, two nulls), three of them because the amount is not finite
        assert (result.views[name].no_usd, result.views[name].usd_not_finite) == (5, 3), name
    row = view_row(result, "wide", W1, 1)
    assert (row["n_def_a"], row["n_def_b"], row["cells"]) == (1, 1, 1)
    # the band [0, 1000) holds no unit: the weights are 0 or at least 1,000
    assert result.views["low"].sums.week.size == 0


def test_a_usd_cell_whose_weights_overflow_is_unusable_and_one_of_huge_finite_amounts_is_usable(tmp_path: Path) -> None:
    first = [(1, 0, 1, FEE_Z, 10_020), (2, 5, -1, FEE_P, 10_002)]
    second = [(11, 0, 1, FEE_Z, 10_020), (12, 5, -1, FEE_P, 10_002)]
    fills = block(D1, B, ref_id=100, a=10_010, b=10_014, units=first)
    fills += block(D1, B + 120 * S, ref_id=110, a=10_010, b=10_014, units=second)
    scenario = Scenario(tmp_path, fills)
    amounts = {(1, 1): 1.7e308, (1, 2): 1.7e308, (1, 11): 1e300, (1, 12): 1e300}
    result = run_with(scenario, ELIGIBLE, AmountBook(scenario.prices, amounts=amounts), specs=[usd_spec("big", "M")])
    assert result.views is not None
    m_z, m_p = m_value(1, 10_012, 10_020), m_value(-1, 10_012, 10_002)
    row = view_row(result, "big", W1, 1)
    # the first cell has a weight that overflows and enters nothing, the second is usable: no raise, a finite sum
    assert row["cells"] == 1
    assert row["sum_w"] == pytest.approx(5e299, **APPROX)
    assert row["sum_wd"] == pytest.approx(5e299 * (m_z - m_p), **APPROX)
    assert (row["n_def_a"], row["n_def_b"]) == (2, 2)
    assert (result.views["big"].no_usd, result.views["big"].usd_not_finite) == (0, 0)


def test_a_usd_cell_of_value_zero_whose_amount_sum_overflows_has_weight_zero_and_is_not_usable(
    tmp_path: Path,
) -> None:
    # Both units sit at the mid 10,012, so each value is exactly 0 and t = 0 is finite. The sum of the two amounts
    # overflows, so the weight is exactly 0: only the guard `w > 0` keeps the cell out. Without it the cell would be
    # usable with w = 0 and the sums would stop the pass. No amount may stop the pass.
    units = [(1, 0, 1, FEE_Z, 10_012), (2, 5, -1, FEE_P, 10_012)]
    fills = block(D1, B, ref_id=100, a=10_010, b=10_014, units=units)
    scenario = Scenario(tmp_path, fills)
    assert m_value(1, 10_012, 10_012) == 0.0 and m_value(-1, 10_012, 10_012) == 0.0
    amounts = {(1, 1): 1.7e308, (1, 2): 1.7e308}
    result = run_with(scenario, ELIGIBLE, AmountBook(scenario.prices, amounts=amounts), specs=[usd_spec("zero", "M")])
    assert result.views is not None
    row = view_row(result, "zero", W1, 1)
    assert row["cells"] == 0
    assert row["sum_w"] == 0.0
    assert (row["n_def_a"], row["n_def_b"]) == (1, 1)
    assert (result.views["zero"].no_usd, result.views["zero"].usd_not_finite) == (0, 0)


def test_leg_t_members_of_an_event_in_the_next_file_add_to_its_amount(tmp_path: Path) -> None:
    ids = Ids()
    x_z, x_p = micros(D1, 23, 59, 45), micros(D1, 23, 59, 20)
    fills, first = t_event(ids, D1, x_z, price=10_030, side=1, fee=FEE_Z)
    late = ids.take(1)
    # a second print of the same order and the same clock, written in the file of the next day
    fills.append(fill(D2, late, x_z, 10_030, side=1, taker_fee=FEE_Z, order=8_000_000 + first[0]))
    more, event_p = t_event(ids, D1, x_p, price=10_005, side=-1, fee=FEE_P)
    fills += more
    scenario = Scenario(tmp_path, fills)
    assert scenario.days == [D1, D2]
    amounts = {(1, first[0]): 1_500.0, (1, late): 2_500.0, (1, event_p[0]): 1_000.0}
    result = run_with(scenario, ELIGIBLE, AmountBook(scenario.prices, amounts=amounts), specs=[usd_spec("usd")])
    gz, gp = g_value(1, 10_030, MID_Z), g_value(-1, 10_005, MID_P)
    row = view_row(result, "usd", W1, 1)
    assert row["cells"] == 1
    assert row["sum_w"] == pytest.approx(4_000.0 / 5_000.0 * 1_000.0, **APPROX)  # 800
    assert row["sum_wd"] == pytest.approx(800.0 * (gz - gp), **APPROX)
    assert (row["n_def_a"], row["n_def_b"]) == (1, 1)
