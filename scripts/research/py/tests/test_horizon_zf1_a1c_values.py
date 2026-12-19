"""Tests of horizon.zf1.accumulate, Part A1c, part 1: the value forms of a view spec and its histograms, by hand.

Every expected value is computed in the test from the fixture's own numbers with `math.log` (`g_value` and `m_value` of
the A1b support) and compared with `pytest.approx(rel=1e-12)`, since `numpy.log` may differ from `math.log` by an ulp.
Every fixture keeps `|d|` at least 1 bp. The references of the taker events are those of `t_event` in the A1c support
module (their mids are listed there). No test could be run where this file was written: the lead runs them.
"""

from __future__ import annotations

import datetime as dt
import math
from pathlib import Path

import pytest

from horizon.zf1 import accumulate, estimate, fields, lock
from tests.test_horizon_zf1_a1_skeleton_support import micros
from tests.test_horizon_zf1_a1b_support import D1, FEE_P, FEE_Z, W1, B, S, Scenario, fill, g_value, m_value
from tests.test_horizon_zf1_a1c_support import (
    APPROX,
    MID_140,
    MID_300,
    MID_600,
    MID_NEAR,
    AmountBook,
    Ids,
    run_with,
    slot_units,
    spec,
    t_event,
    view_row,
)

ELIGIBLE = {(1, W1): 1.0}
Z, P = fields.Z, fields.P


def bin_of(value: float) -> int:
    """The bin of a clipped value, by the rule of `estimate.bin_index` written out in plain Python."""
    return min(math.floor((value + lock.CLIP) / float(lock.MEDIAN_BIN_BPS)), estimate.bin_count() - 1)


def _t_fixture(tmp_path: Path) -> Scenario:
    """Market 1, one day. Minute 0: a Z taker buy at B + 10 s (price 10,030) and a P taker sell at B + 30 s (10,005),
    each with the six references of `t_event`. Minute 1: a Z taker buy at B + 70 s (10,030) whose only references are
    the +1 print at 10,010 (x - 450 ms) and the -1 print at 10,012 (x - 400 ms): its mid is 10,011 at -1 microsecond,
    at -140 ms and at -300 ms, and nothing is fresh at -600 ms (the print before is 39 s earlier)."""
    ids = Ids()
    fills = []
    for x, price, side, fee in ((B + 10 * S, 10_030, 1, FEE_Z), (B + 30 * S, 10_005, -1, FEE_P)):
        fills += t_event(ids, D1, x, price=price, side=side, fee=fee)[0]
    x = B + 70 * S
    first = ids.take(2)
    fills += [fill(D1, first, x - 450_000, 10_010, side=1), fill(D1, first + 1, x - 400_000, 10_012, side=-1)]
    fills += t_event(ids, D1, x, price=10_030, side=1, fee=FEE_Z, refs=False)[0]
    return Scenario(tmp_path, fills, extra_t_offsets_us=(-1, -600_000))


# ---------------------------------------------------------------- VALUE_OWN


def test_leg_t_own_values_at_a_hold_other_than_the_judged_one(tmp_path: Path) -> None:
    scenario = _t_fixture(tmp_path)
    specs = [
        spec("own_300", classes=(Z, P), offsets=(-300_000, -300_000), hist=True),
        spec("own_600", classes=(Z, P), offsets=(-600_000, -600_000)),
    ]
    result = run_with(scenario, ELIGIBLE, AmountBook(scenario.prices), specs=specs)
    # both classes at 300 ms: mid 10,011 for the three events (the minute-1 event sees 10,011 as well)
    g_z, g_p = g_value(1, 10_030, MID_300), g_value(-1, 10_005, MID_300)
    assert abs(g_z - g_p) >= 1
    # the judged hold of class P is 140 ms, whose mid is 10,016: the spec is not the judged leg
    assert abs(g_value(-1, 10_005, MID_140) - g_p) > 4
    row = view_row(result, "own_300", W1, 1)
    assert (row["cells"], row["sum_w"], row["s_star"]) == (1, 0.5, 1.0)
    assert row["sum_wd"] == pytest.approx(0.5 * (g_z - g_p), **APPROX)
    assert row["sum_clip_a"] == pytest.approx(2 * g_z, **APPROX)  # the minute-1 event is in no cell, in the sum
    assert row["sum_clip_b"] == pytest.approx(g_p, **APPROX)
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (2, 1, 0, 0)
    # both classes at 600 ms: mid 10,002. The minute-1 event has no fresh reference there: undefined, in no cell
    g_z6, g_p6 = g_value(1, 10_030, MID_600), g_value(-1, 10_005, MID_600)
    assert abs(g_z6 - g_p6) >= 1
    row = view_row(result, "own_600", W1, 1)
    assert (row["cells"], row["sum_w"]) == (1, 0.5)
    assert row["sum_wd"] == pytest.approx(0.5 * (g_z6 - g_p6), **APPROX)
    assert row["sum_clip_a"] == pytest.approx(g_z6, **APPROX)
    assert row["sum_clip_b"] == pytest.approx(g_p6, **APPROX)
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (1, 1, 1, 0)
    assert slot_units(result, "own_600") == (2, 1)


def test_leg_m_own_value_at_an_extra_offset(tmp_path: Path) -> None:
    # A unit of class Z (a taker buy, side +1) at B + 10 s, price 10,050, and a unit of class P (a taker sell, side -1)
    # at B + 30 s, price 10,030. Each has a +1 print (10,040) at x + 4 s and a -1 print (10,044) at x + 4.5 s, so the
    # reference at x + 5 s is 10,040 and 10,044, mid 10,042 for both. At the judged offset +1 s there is none yet.
    ids = Ids()
    fills = []
    for x, side, fee, price in ((B + 10 * S, 1, FEE_Z, 10_050), (B + 30 * S, -1, FEE_P, 10_030)):
        first = ids.take(3)
        fills += [
            fill(D1, first, x, price, side=side, maker_fee=fee),
            fill(D1, first + 1, x + 4 * S, 10_040, side=1),
            fill(D1, first + 2, x + 4 * S + 500_000, 10_044, side=-1),
        ]
    scenario = Scenario(tmp_path, fills, extra_m_offsets_us=(5 * S,))
    specs = [
        spec("m_5s", "M", classes=(Z, P), offsets=(5 * S, 5 * S)),
        spec("m_judged", "M", classes=(Z, P)),
    ]
    result = run_with(scenario, ELIGIBLE, AmountBook(scenario.prices), specs=specs)
    m_z, m_p = m_value(1, 10_042, 10_050), m_value(-1, 10_042, 10_030)
    assert abs(m_z - m_p) >= 1
    row = view_row(result, "m_5s", W1, 1)
    assert (row["cells"], row["sum_w"]) == (1, 0.5)
    assert row["sum_wd"] == pytest.approx(0.5 * (m_z - m_p), **APPROX)
    assert row["sum_clip_a"] == pytest.approx(m_z, **APPROX)
    assert row["sum_clip_b"] == pytest.approx(m_p, **APPROX)
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (1, 1, 0, 0)
    # the same units at the judged offset (+1 s) have no reference yet: the +5 s spec reads one the judged hold cannot
    row = view_row(result, "m_judged", W1, 1)
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (0, 0, 1, 1)
    assert (row["cells"], row["sum_w"], row["sum_wd"]) == (0, 0.0, 0.0)


# ---------------------------------------------------------------- VALUE_TWO_REF


def test_leg_t_two_reference_values_the_spread_free_drift_and_the_window_before_the_hold(tmp_path: Path) -> None:
    scenario = _t_fixture(tmp_path)
    specs = [
        spec("drift", classes=(Z, P), value=accumulate.VALUE_TWO_REF, offsets=((-1, -300_000), (-1, -300_000))),
        spec("window", classes=(Z, P), value=accumulate.VALUE_TWO_REF, offsets=((-300_000, -600_000),) * 2),
    ]
    result = run_with(scenario, ELIGIBLE, AmountBook(scenario.prices), specs=specs)
    # the drift s x bps(mid(-1), mid(-D)): mids 10,022 and 10,011 for the first two events, 10,011 and 10,011 (value 0)
    # for the minute-1 event
    v_z, v_p = g_value(1, MID_NEAR, MID_300), g_value(-1, MID_NEAR, MID_300)
    assert abs(v_z - v_p) >= 1
    row = view_row(result, "drift", W1, 1)
    assert (row["cells"], row["sum_w"]) == (1, 0.5)
    assert row["sum_wd"] == pytest.approx(0.5 * (v_z - v_p), **APPROX)
    assert row["sum_clip_a"] == pytest.approx(v_z + 0.0, **APPROX)
    assert row["sum_clip_b"] == pytest.approx(v_p, **APPROX)
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (2, 1, 0, 0)
    # the window before the hold: mids 10,011 and 10,002. The minute-1 event has its far reference undefined (the near
    # one is defined), so it is counted in n_undef and is in no cell
    w_z, w_p = g_value(1, MID_300, MID_600), g_value(-1, MID_300, MID_600)
    assert abs(w_z - w_p) >= 1
    row = view_row(result, "window", W1, 1)
    assert (row["cells"], row["sum_w"]) == (1, 0.5)
    assert row["sum_wd"] == pytest.approx(0.5 * (w_z - w_p), **APPROX)
    assert row["sum_clip_a"] == pytest.approx(w_z, **APPROX)
    assert row["sum_clip_b"] == pytest.approx(w_p, **APPROX)
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (1, 1, 1, 0)


# ---------------------------------------------------------------- the histograms


def test_a_histogram_per_slot_over_the_weeks_that_hold_a_defined_unit(tmp_path: Path) -> None:
    scenario = _t_fixture(tmp_path)
    specs = [
        spec("with", classes=(Z, P), offsets=(-300_000, -300_000), hist=True),
        spec("without", classes=(Z, P), offsets=(-300_000, -300_000)),
        spec("level", kind=estimate.KIND_LEVEL, classes=(P,), offsets=(-300_000,), hist=True),
        spec("window", classes=(Z, P), value=accumulate.VALUE_TWO_REF, offsets=((-300_000, -600_000),) * 2, hist=True),
    ]
    result = run_with(scenario, ELIGIBLE, AmountBook(scenario.prices), specs=specs)
    assert result.views is not None
    g_z, g_p = g_value(1, 10_030, MID_300), g_value(-1, 10_005, MID_300)
    hist_z, hist_p = result.views["with"].hist
    assert hist_z is not None and hist_p is not None
    assert hist_z.week.tolist() == [W1] == hist_p.week.tolist()
    assert hist_z.counts.shape == (1, estimate.bin_count())
    assert hist_z.counts.sum() == 2 and hist_z.counts[0, bin_of(g_z)] == 2
    assert hist_p.counts.sum() == 1 and hist_p.counts[0, bin_of(g_p)] == 1
    assert result.views["without"].hist == (None, None)
    # a level spec has one slot, hence one histogram
    (level,) = result.views["level"].hist
    assert level is not None and level.counts.sum() == 1 and level.counts[0, bin_of(g_p)] == 1
    # the undefined unit of the window spec enters no histogram
    hist_wz, hist_wp = result.views["window"].hist
    assert hist_wz is not None and hist_wp is not None
    assert hist_wz.counts.sum() == 1 and hist_wp.counts.sum() == 1


def _hist_fixture(tmp_path: Path) -> Scenario:
    """Market 1 over eight days, D1 (a Monday, the week W1) to D8 (the Monday of the week W1 + 7). Five Z taker events
    at the 300 ms hold, whose mid is 10,011: in W1 a buy at 10,011 (value exactly 0), a buy at 10,100 (raw value above
    +50, clipped to +50) and a buy at 9,900 (raw value below -50, clipped to -50), in W1 + 7 a buy at 10,030 and a sell
    at 10,020. D2 to D7 hold one filler print each."""
    ids = Ids()
    fills = []
    for k, (price, side) in enumerate(((10_011, 1), (10_100, 1), (9_900, 1))):
        fills += t_event(ids, D1, B + (10 + 10 * k) * S, price=price, side=side, fee=FEE_Z)[0]
    d8 = D1 + dt.timedelta(days=7)
    for k, (price, side) in enumerate(((10_030, 1), (10_020, -1))):
        fills += t_event(ids, d8, micros(d8, 12) + (10 + 10 * k) * S, price=price, side=side, fee=FEE_Z)[0]
    for offset in range(1, 7):
        day = D1 + dt.timedelta(days=offset)
        fills.append(fill(day, ids.take(1), micros(day, 12), 10_000, side=1))
    return Scenario(tmp_path, fills)


def test_a_level_spec_clipped_values_land_in_the_end_bins_and_the_median_is_read_by_hand(tmp_path: Path) -> None:
    scenario = _hist_fixture(tmp_path)
    w2 = W1 + 7
    eligible = {(1, W1): 1.0, (1, w2): 1.0}
    level = spec("level", kind=estimate.KIND_LEVEL, classes=(Z,), offsets=(-300_000,), hist=True)
    result = run_with(scenario, eligible, AmountBook(scenario.prices), specs=[level])
    assert result.views is not None
    v4, v5 = g_value(1, 10_030, MID_300), g_value(-1, 10_020, MID_300)
    # the clipped values: 0, +50 and -50 in the first week, v4 and v5 in the second
    assert g_value(1, 10_100, MID_300) > lock.CLIP and g_value(1, 9_900, MID_300) < -lock.CLIP
    assert 0 < v4 < lock.CLIP and -lock.CLIP < v5 < 0
    sums = result.views["level"].sums
    assert sums.week.tolist() == [W1, w2] and sums.market.tolist() == [1, 1]
    assert sums.n_def_a.tolist() == [3, 2] and sums.n_undef_a.tolist() == [0, 0]
    assert sums.n_def_b.tolist() == [0, 0] and sums.n_undef_b.tolist() == [0, 0]
    assert sums.sum_clip_a[0] == 0.0  # 0 + 50 - 50
    assert sums.sum_clip_a[1] == pytest.approx(v4 + v5, **APPROX)
    assert sums.sum_clip_b.tolist() == [0.0, 0.0]
    # a level has no cell: cells, sum_w and sum_wd are exactly zero
    assert sums.cells.tolist() == [0, 0]
    assert sums.sum_w.tolist() == [0.0, 0.0] and sums.sum_wd.tolist() == [0.0, 0.0]
    # the weekly means by `estimate.view`: week 1 is 0, week 2 is (v4 + v5) / 2, and theta is their mean
    seen = estimate.view(sums, 1.0, [W1, w2], "T", estimate.KIND_LEVEL)
    assert seen.weeks_used == 2
    assert seen.theta == pytest.approx((0.0 + (v4 + v5) / 2) / 2, **APPROX)
    assert seen.h == seen.theta
    # the histogram: weeks in order, the end bins for the clipped values
    (hist,) = result.views["level"].hist
    assert hist is not None
    assert hist.week.tolist() == [W1, w2]
    assert hist.counts.shape == (2, estimate.bin_count())
    top, bottom = estimate.bin_count() - 1, 0
    expected_first = {bin_of(0.0): 1, top: 1, bottom: 1}
    expected_second = {bin_of(v4): 1, bin_of(v5): 1}
    assert bin_of(50.0) == top and bin_of(-50.0) == bottom and bin_of(0.0) == 5000
    for row, expected in ((0, expected_first), (1, expected_second)):
        found = {int(i): int(hist.counts[row, i]) for i in hist.counts[row].nonzero()[0]}
        assert found == expected
    # the median by hand: five values, the middle one is the exact zero, bin 5000, whose centre is 0.005
    median = estimate.median_from_histogram(hist, [W1, w2])
    assert median.reason is None
    assert median.value == pytest.approx(-lock.CLIP + (5000 + 0.5) * 0.01, abs=1e-9)
    first_week = estimate.median_from_histogram(hist, [W1])
    assert first_week.value == pytest.approx(0.005, abs=1e-9)
    assert estimate.median_from_histogram(hist, []).reason == estimate.REASON_EMPTY
