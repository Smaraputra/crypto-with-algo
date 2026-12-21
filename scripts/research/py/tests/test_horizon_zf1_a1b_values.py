"""Tests of horizon.zf1.accumulate, part 1 (Part A1b): the values of the two legs, the clipping and the cells, by hand.

Every expected value is computed in the test from the fixture's own numbers with `math.log` (`m_value`, `g_value` of the
support module) and compared with `pytest.approx(rel=1e-12)`, since `numpy.log` may differ from `math.log` by an ulp.
Every fixture keeps `|d|` at least 1 bp, and the comparisons add `abs=1e-9` besides. These hand tests are pins of Part
A1b: Part A1c may not change them. The references of each fixture are worked out in its comments.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from horizon.zf1 import accumulate, lock
from tests.test_horizon_zf1_a1_skeleton_support import micros
from tests.test_horizon_zf1_a1b_support import (
    D1,
    D2,
    D3,
    FEE_P,
    FEE_Z,
    W1,
    B,
    S,
    Scenario,
    block,
    clip,
    fill,
    g_value,
    m_value,
    sums_row,
    t_block,
    tally_row,
)

APPROX = {"rel": 1e-12, "abs": 1e-9}


# ---------------------------------------------------------------- leg M


def test_leg_m_by_hand_with_a_taker_buy_a_taker_sell_and_the_print_serving_itself(tmp_path: Path) -> None:
    # market 1, side +1 is a taker buy. Z makers are ids 1 and 2, P makers ids 3 and 4. The judged offset is +1 s.
    # ids 1, 2 (x = B, B + 0.5 s): u = B + 1 s and B + 1.5 s. `a` is the last +1 print at or before u: id 1 (id 3 is
    # at B + 3 s), which is the unit 1 itself. `b` is the last -1 print: id 2, the unit 2 itself.
    # mid = (10,000 + 10,020) / 2.
    # ids 3, 4 (x = B + 3 s, B + 3.5 s): u = B + 4 s and B + 4.5 s. `a` is id 3 and `b` is id 4, both the units
    # themselves. mid = (10,040 + 10,070) / 2.
    fills = [
        fill(D1, 1, B, 10_000, side=1, maker_fee=FEE_Z),
        fill(D1, 2, B + 500_000, 10_020, side=-1, maker_fee=FEE_Z),
        fill(D1, 3, B + 3 * S, 10_040, side=1, maker_fee=FEE_P),
        fill(D1, 4, B + 3 * S + 500_000, 10_070, side=-1, maker_fee=FEE_P),
    ]
    scenario = Scenario(tmp_path, fills)
    result = scenario.priced({(1, W1): 2.0})
    mid_a, mid_b = (10_000 + 10_020) / 2, (10_040 + 10_070) / 2
    m = [
        m_value(1, mid_a, 10_000),
        m_value(-1, mid_a, 10_020),
        m_value(1, mid_b, 10_040),
        m_value(-1, mid_b, 10_070),
    ]
    assert all(abs(v) < lock.CLIP for v in m)
    d = (m[0] + m[1]) / 2 - (m[2] + m[3]) / 2
    assert abs(d) >= 1
    assert result.sums is not None
    row = sums_row(result.sums["M"], W1, 1)
    assert row["cells"] == 1
    assert row["sum_w"] == 1.0  # n_z = 2, n_p = 2: w = 2 x 2 / 4
    assert row["sum_wd"] == pytest.approx(d, **APPROX)
    assert row["sum_clip_a"] == pytest.approx(m[0] + m[1], **APPROX)
    assert row["sum_clip_b"] == pytest.approx(m[2] + m[3], **APPROX)
    assert row["s_star"] == 2.0
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (2, 2, 0, 0)
    tally = tally_row(result.tally, "M", W1, 1)
    assert (tally["judged_prints"], tally["cells"], tally["w_sum"]) == (4, 1, 1.0)
    # coverage: at -300 ms the ids 1 and 2 have no reference (id 2 has an `a` and no `b`), ids 3 and 4 have both
    assert tally["covered"] == 2
    # leg T of the same prints is of class OTHER on every unit (the taker fee value of the fixture is 99)
    assert tally_row(result.tally, "T", W1, 1)["units_by_class"] == [0, 0, 0, 0, 4, 0]


# ---------------------------------------------------------------- leg T


def test_leg_t_takes_the_smallest_id_print_of_an_event_and_each_class_its_own_hold(tmp_path: Path) -> None:
    # reference prints (class OTHER): id 1 (+1) at B + 9.0 s, id 2 (-1) at 9.5 s, id 3 (+1) at 9.9 s, id 4 (-1) at
    # 10.05 s. Event E1: the ids 21, 22, 23 at B + 10.0 s, one taker order id 5001 (the event rule "order" allows mixed
    # sides): id 21 side -1, ids 22 and 23 side +1, taker class Z. Its smallest id is 21, price 10,002, side -1, so the
    # event's value uses the side -1 and not the +1 of the later prints. Event E2: id 31 at B + 10.2 s, side +1, taker
    # class P, price 10,040.
    # E1 (class Z, hold 300 ms): u = B + 9.7 s. `a` is id 1 (id 3 is later than u), `b` is id 2: mid = 10,005.
    # E2 (class P, hold 140 ms): u = B + 10.06 s. `a` is the last +1 print by (x, id) at or before u: id 23 (price
    # 10,060, at 10.0 s, later than id 3 at 9.9 s), `b` is id 4 (10.05 s): mid = (10,060 + 10,030) / 2 = 10,045.
    # Both events are in the minute of B and make one usable cell.
    fills = [
        fill(D1, 1, B + 9 * S, 10_000, side=1),
        fill(D1, 2, B + 9 * S + 500_000, 10_010, side=-1),
        fill(D1, 3, B + 9 * S + 900_000, 10_020, side=1),
        fill(D1, 4, B + 10 * S + 50_000, 10_030, side=-1),
        *(
            fill(D1, 21 + k, B + 10 * S, p, side=side, taker_fee=FEE_Z, order=5001)
            for k, (p, side) in enumerate(((10_002, -1), (10_050, 1), (10_060, 1)))
        ),
        fill(D1, 31, B + 10 * S + 200_000, 10_040, side=1, taker_fee=FEE_P),
    ]
    result = Scenario(tmp_path, fills).priced({(1, W1): 1.0})
    mid_z, mid_p = (10_000 + 10_010) / 2, (10_060 + 10_030) / 2
    g_z = g_value(-1, 10_002, mid_z)
    g_p = g_value(1, 10_040, mid_p)
    assert abs(g_z) < lock.CLIP and abs(g_p) < lock.CLIP and abs(g_z - g_p) >= 1
    # with the hold of class Z (300 ms) the class P event would see u = B + 9.9 s, a = id 3, b = id 2: another mid
    assert abs(g_value(1, 10_040, (10_020 + 10_010) / 2) - g_p) > 5
    # with the side of a later print of E1 (+1) in place of the smallest id's (-1) the event value would differ
    assert abs(g_value(1, 10_002, mid_z) - g_z) > 5
    assert result.sums is not None
    row = sums_row(result.sums["T"], W1, 1)
    assert row["cells"] == 1
    assert row["sum_w"] == 0.5
    assert row["sum_wd"] == pytest.approx(0.5 * (g_z - g_p), **APPROX)
    assert row["sum_clip_a"] == pytest.approx(g_z, **APPROX)
    assert row["sum_clip_b"] == pytest.approx(g_p, **APPROX)
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (1, 1, 0, 0)
    tally = tally_row(result.tally, "T", W1, 1)
    # the six events: ids 1 to 4 (class OTHER), E1 (class Z, one event of three prints) and E2 (class P)
    assert tally["units_by_class"] == [1, 1, 0, 0, 4, 0]
    # leg M of the same prints: eight prints, every maker class OTHER
    assert tally_row(result.tally, "M", W1, 1)["units_by_class"] == [0, 0, 0, 0, 8, 0]
    assert tally_row(result.tally, "M", W1, 1)["judged_prints"] == 8
    assert result.sums["M"].week.size == 0


def test_leg_t_events_of_one_block_all_see_the_same_references_at_both_holds(tmp_path: Path) -> None:
    # a T block: references at t0 (+1, 10,000) and t0 + 0.1 s (-1, 10,010), the events at t0 + 0.5 s and 0.51 s
    t0 = micros(D1, 14)
    fills = t_block(
        D1,
        t0,
        ref_id=40,
        a=10_000,
        b=10_010,
        events=[(51, 500, 1, FEE_Z, 10_020), (52, 510, -1, FEE_P, 9_990)],
    )
    result = Scenario(tmp_path, fills).priced({(1, W1): 1.0})
    mid = 10_005.0
    g_z, g_p = g_value(1, 10_020, mid), g_value(-1, 9_990, mid)
    assert result.sums is not None
    row = sums_row(result.sums["T"], W1, 1)
    assert row["sum_wd"] == pytest.approx(0.5 * (g_z - g_p), **APPROX)
    assert row["sum_clip_a"] == pytest.approx(g_z, **APPROX)
    assert row["sum_clip_b"] == pytest.approx(g_p, **APPROX)


# ---------------------------------------------------------------- clipping


def test_clip_values_clips_what_is_above_clip_and_counts_it_but_not_a_value_of_exactly_clip() -> None:
    raw = np.array([lock.CLIP + 1, -(lock.CLIP + 1), lock.CLIP, -lock.CLIP], dtype=np.float64)
    clipped, count = accumulate.clip_values(raw)
    assert clipped.tolist() == [lock.CLIP, -lock.CLIP, lock.CLIP, -lock.CLIP]
    assert count == 2
    inside, none = accumulate.clip_values(np.array([0.0, 49.999, -49.999]))
    assert inside.tolist() == [0.0, 49.999, -49.999]
    assert none == 0
    empty, zero = accumulate.clip_values(np.zeros(0))
    assert empty.size == 0 and zero == 0


def test_a_pass_clips_values_far_above_and_below_clip_and_counts_them_by_leg_and_class(tmp_path: Path) -> None:
    # a block with a = 10,300 and b = 9,700, so mid = 10,000 for the four units. m_j = -s_j x bps(10,000, p_j):
    # id 1 (Z, +1, 10,000): 0. id 2 (Z, -1, 10,150): about -148.9, clipped to -50 and counted. id 3 (P, +1, 10,300):
    # about +295.6, clipped to +50. id 4 (P, -1, 9,700): about +304.6, clipped to +50.
    fills = block(
        D1,
        B,
        ref_id=10,
        a=10_300,
        b=9_700,
        units=[
            (1, 0, 1, FEE_Z, 10_000),
            (2, 10, -1, FEE_Z, 10_150),
            (3, 20, 1, FEE_P, 10_300),
            (4, 30, -1, FEE_P, 9_700),
        ],
    )
    result = Scenario(tmp_path, fills).priced({(1, W1): 1.0})
    raw = [
        m_value(1, 10_000, 10_000),
        m_value(-1, 10_000, 10_150),
        m_value(1, 10_000, 10_300),
        m_value(-1, 10_000, 9_700),
    ]
    assert [abs(v) > lock.CLIP for v in raw] == [False, True, True, True]
    assert result.clipped == {("M", "Z"): 1, ("M", "P"): 2, ("T", "Z"): 0, ("T", "P"): 0}
    assert result.sums is not None
    row = sums_row(result.sums["M"], W1, 1)
    assert row["sum_clip_a"] == pytest.approx(clip(raw[0]) + clip(raw[1]), **APPROX)
    assert row["sum_clip_b"] == pytest.approx(clip(raw[2]) + clip(raw[3]), **APPROX)
    # the clipped values enter the cell: d = (0 - 50) / 2 - (50 + 50) / 2 = -75, w = 1
    assert row["sum_wd"] == pytest.approx(-75.0, **APPROX)
    assert row["sum_w"] == 1.0


# ---------------------------------------------------------------- an undefined reference and the cells


def test_a_unit_with_an_undefined_reference_is_counted_in_n_undef_and_is_in_no_cell(tmp_path: Path) -> None:
    # two +1 prints and no -1 print anywhere: the `b` of every reference is missing
    fills = [
        fill(D1, 1, B, 10_000, side=1, maker_fee=FEE_Z),
        fill(D1, 2, B + 100_000, 10_010, side=1, maker_fee=FEE_P),
    ]
    result = Scenario(tmp_path, fills).priced({(1, W1): 1.5})
    assert result.sums is not None
    row = sums_row(result.sums["M"], W1, 1)
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (0, 0, 1, 1)
    # a row with units and no usable cell: no cell, exactly 0.0 in the two sums, its own s_star
    assert (row["cells"], row["sum_wd"], row["sum_w"], row["s_star"]) == (0, 0.0, 0.0, 1.5)
    assert (row["sum_clip_a"], row["sum_clip_b"]) == (0.0, 0.0)
    tally = tally_row(result.tally, "M", W1, 1)
    assert (tally["judged_prints"], tally["covered"], tally["cells"], tally["w_sum"]) == (2, 0, 0, 0.0)
    assert result.sums["T"].week.size == 0


def test_a_cell_of_two_z_units_and_one_p_unit_and_a_cell_of_z_units_only(tmp_path: Path) -> None:
    # block 1 at B: a = 10,000 and b = 10,010, mid = 10,005. Units: id 1 (Z, +1, 10,000), id 2 (Z, -1, 10,020), id 3 (P,
    # +1, 10,030). One cell of the minute 12:00 with n_z = 2, n_p = 1: d = (m1 + m2) / 2 - m3, w = 2 x 1 / 3.
    # block 2 at B + 60 s (the minute 12:01): a = 10,000 and b = 10,020, mid = 10,010. Unit: id 20 (Z, +1, 10,050).
    # A cell of one Z unit and no P unit is not usable, and its unit is still in n_def_a and in sum_clip_a.
    fills = [
        *block(
            D1,
            B,
            ref_id=10,
            a=10_000,
            b=10_010,
            units=[(1, 0, 1, FEE_Z, 10_000), (2, 10, -1, FEE_Z, 10_020), (3, 20, 1, FEE_P, 10_030)],
        ),
        *block(D1, B + 60 * S, ref_id=30, a=10_000, b=10_020, units=[(20, 0, 1, FEE_Z, 10_050)]),
    ]
    result = Scenario(tmp_path, fills).priced({(1, W1): 1.0})
    m1, m2, m3 = m_value(1, 10_005, 10_000), m_value(-1, 10_005, 10_020), m_value(1, 10_005, 10_030)
    m20 = m_value(1, 10_010, 10_050)
    assert all(abs(v) < lock.CLIP for v in (m1, m2, m3, m20))
    d = (m1 + m2) / 2 - m3
    assert abs(d) >= 1
    w = 2 * 1 / 3
    assert result.sums is not None
    row = sums_row(result.sums["M"], W1, 1)
    assert row["cells"] == 1
    assert row["sum_w"] == pytest.approx(w, **APPROX)
    assert row["sum_wd"] == pytest.approx(w * d, **APPROX)
    assert row["sum_clip_a"] == pytest.approx(m1 + m2 + m20, **APPROX)
    assert row["sum_clip_b"] == pytest.approx(m3, **APPROX)
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (3, 1, 0, 0)
    tally = tally_row(result.tally, "M", W1, 1)
    assert tally["cells"] == 1
    assert tally["w_sum"] == pytest.approx(w, **APPROX)
    assert tally["judged_prints"] == 8
    assert tally["units_by_class"] == [3, 1, 0, 0, 4, 0]


# ---------------------------------------------------------------- a cell across midnight


def test_a_cell_across_midnight_is_flushed_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # unit 1 (id 1, class Z, +1, price 10,000) is in the file of D1 at 23:59:30, with references id 10 (+1, 10,000) at
    # 23:59:30.5 and id 11 (-1, 10,010) at 23:59:30.8: u = 23:59:31, mid = 10,005. Unit 2 (id 2, class P, -1, price
    # 10,040) is in the file of D2 at 23:59:45 of D1, with references id 12 (+1, 10,020) at 23:59:45.2 and id 13 (-1,
    # 10,030) at 23:59:45.5: u = 23:59:46, mid = 10,025. Both are in the minute 23:59 of D1 and of the week of D1.
    # The window of D1 settles units below D1 18:00 only, so the cell is pending after it and is flushed with its two
    # units by the window of D2 (the last one).
    fills = [
        fill(D1, 1, micros(D1, 23, 59, 30), 10_000, side=1, maker_fee=FEE_Z),
        fill(D1, 10, micros(D1, 23, 59, 30, 500_000), 10_000, side=1),
        fill(D1, 11, micros(D1, 23, 59, 30, 800_000), 10_010, side=-1),
        fill(D2, 2, micros(D1, 23, 59, 45), 10_040, side=-1, maker_fee=FEE_P),
        fill(D2, 12, micros(D1, 23, 59, 45, 200_000), 10_020, side=1),
        fill(D2, 13, micros(D1, 23, 59, 45, 500_000), 10_030, side=-1),
    ]
    calls: list[int] = []
    real = accumulate._Leg._flush_cells

    def spy(self: accumulate._Leg, batch: dict[str, np.ndarray]) -> None:
        calls.append(len(batch["id"]))
        real(self, batch)

    monkeypatch.setattr(accumulate._Leg, "_flush_cells", spy)
    result = Scenario(tmp_path, fills).priced({(1, W1): 1.0})
    assert calls == [2]
    m1, m2 = m_value(1, 10_005, 10_000), m_value(-1, 10_025, 10_040)
    assert abs(m1 - m2) >= 1
    assert result.sums is not None
    row = sums_row(result.sums["M"], W1, 1)
    assert row["cells"] == 1
    assert row["sum_w"] == 0.5
    assert row["sum_wd"] == pytest.approx(0.5 * (m1 - m2), **APPROX)
    assert (row["n_def_a"], row["n_def_b"]) == (1, 1)


def test_a_market_week_spanning_several_windows_adds_its_cells_in_the_flush_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # one block at noon of each of D1, D2 and D3 (one week). Each window settles its own noon, so the row is built from
    # three flushes of two units each.
    blocks = [
        (D1, 100, 10_000, 10_020, 10_000, 10_030),
        (D2, 200, 20_000, 20_040, 20_020, 20_060),
        (D3, 300, 30_000, 30_060, 30_000, 30_150),
    ]
    fills = []
    for day, base, a, b, z_price, p_price in blocks:
        fills += block(
            day,
            micros(day, 12),
            ref_id=base + 10,
            a=a,
            b=b,
            units=[(base + 1, 0, 1, FEE_Z, z_price), (base + 2, 10, -1, FEE_P, p_price)],
        )
    calls: list[int] = []
    real = accumulate._Leg._flush_cells

    def spy(self: accumulate._Leg, batch: dict[str, np.ndarray]) -> None:
        calls.append(len(batch["id"]))
        real(self, batch)

    monkeypatch.setattr(accumulate._Leg, "_flush_cells", spy)
    result = Scenario(tmp_path, fills).priced({(1, W1): 1.0})
    assert calls == [2, 2, 2]
    z_values, p_values = [], []
    for _day, _base, a, b, z_price, p_price in blocks:
        mid = (a + b) / 2
        z_values.append(m_value(1, mid, z_price))
        p_values.append(m_value(-1, mid, p_price))
    ds = [z - p for z, p in zip(z_values, p_values, strict=True)]
    assert all(abs(d) >= 1 for d in ds)
    assert result.sums is not None
    row = sums_row(result.sums["M"], W1, 1)
    assert row["cells"] == 3
    assert row["sum_w"] == pytest.approx(1.5, **APPROX)
    assert row["sum_wd"] == pytest.approx(0.5 * sum(ds), **APPROX)
    assert row["sum_clip_a"] == pytest.approx(sum(z_values), **APPROX)
    assert row["sum_clip_b"] == pytest.approx(sum(p_values), **APPROX)
    assert (row["n_def_a"], row["n_def_b"]) == (3, 3)
    tally = tally_row(result.tally, "M", W1, 1)
    assert tally["cells"] == 3
    assert tally["w_sum"] == pytest.approx(1.5, **APPROX)
