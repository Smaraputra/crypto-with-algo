"""Tests of horizon.zf1.accumulate, part 2 (Part A1b): the rows of the tally and of the sums, by hand.

They cover the coverage counts, the class counts, the rows of market-weeks outside the eligible list, a reference file
that is not judged, a month that is excluded, the scope "other", and the equality of the two passes. Every reference is
worked out in the comments of its fixture. No test could be run where this file was written: the lead runs them.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from horizon.zf1 import accumulate, lock
from tests.test_horizon_zf1_a1_skeleton_support import TYPES, day_number, micros, run_walk
from tests.test_horizon_zf1_a1b_support import (
    D0,
    D1,
    D2,
    D3,
    FEE_ADV,
    FEE_OTHER,
    FEE_P,
    FEE_PLUS,
    FEE_Z,
    W1,
    B,
    S,
    Scenario,
    assert_same_arrays,
    block,
    fill,
    m_value,
    same_array,
    sums_arrays,
    sums_row,
    tally_arrays,
    tally_row,
)

APPROX = {"rel": 1e-12, "abs": 1e-9}


# ---------------------------------------------------------------- the rows of three markets


def test_rows_of_three_markets_eligible_z_only_and_outside_the_list(tmp_path: Path) -> None:
    # market 1: a block at B with units ids 1 to 5 of the maker classes Z, P, PLUS, ADV and OTHER and the two reference
    # prints (ids 10, 11, class OTHER): seven judged prints. a = 10,000 and b = 10,020, so mid = 10,010 for every unit.
    # Market 2 (eligible): a block with two Z units only (ids 21, 22), refs 30, 31. a = 2,000, b = 2,010: mid = 2,005.
    # Market 5 (perp, NOT in the eligible list): a block with a Z unit and a P unit far from the mid 10,000 (a = 10,300,
    # b = 9,700), refs 70, 71, and a lone Z unit (id 60) one hour later with no fresh reference: undefined.
    types = {**TYPES, 5: "perp"}
    fills = [
        *block(
            D1,
            B,
            ref_id=10,
            a=10_000,
            b=10_020,
            units=[
                (1, 0, 1, FEE_Z, 10_000),
                (2, 10, -1, FEE_P, 10_040),
                (3, 20, 1, FEE_PLUS, 10_010),
                (4, 30, -1, FEE_ADV, 10_020),
                (5, 40, 1, FEE_OTHER, 10_030),
            ],
        ),
        *block(
            D1,
            B,
            ref_id=30,
            a=2_000,
            b=2_010,
            units=[(21, 0, 1, FEE_Z, 2_000), (22, 10, -1, FEE_Z, 2_010)],
            market=2,
        ),
        *block(
            D1,
            B,
            ref_id=70,
            a=10_300,
            b=9_700,
            units=[(51, 0, 1, FEE_Z, 10_300), (52, 10, -1, FEE_P, 10_150)],
            market=5,
        ),
        fill(D1, 60, B + 3600 * S, 9_900, market=5, side=1, maker_fee=FEE_Z),
    ]
    result = Scenario(tmp_path, fills, types=types).priced({(1, W1): 2.0, (2, W1): 3.0})
    tally = result.tally
    assert tally.week.tolist() == [W1, W1, W1]
    assert tally.market.tolist() == [1, 2, 5]
    # market 1: the references of the two ref prints are defined at both offsets (the unit prints before them are
    # there at -300 ms), the five units are not covered (nothing precedes the block)
    one = tally_row(tally, "M", W1, 1)
    assert (one["judged_prints"], one["covered"], one["cells"], one["w_sum"]) == (7, 2, 1, 0.5)
    assert one["units_by_class"] == [1, 1, 1, 1, 3, 0]
    assert (one["n_def_a"], one["n_def_b"], one["n_undef_a"], one["n_undef_b"]) == (1, 1, 0, 0)
    two = tally_row(tally, "M", W1, 2)
    assert (two["judged_prints"], two["covered"], two["cells"], two["w_sum"]) == (4, 2, 0, 0.0)
    assert two["units_by_class"] == [2, 0, 0, 0, 2, 0]
    five = tally_row(tally, "M", W1, 5)
    assert (five["judged_prints"], five["covered"], five["cells"], five["w_sum"]) == (5, 2, 1, 0.5)
    assert five["units_by_class"] == [2, 1, 0, 0, 2, 0]
    assert (five["n_def_a"], five["n_def_b"], five["n_undef_a"], five["n_undef_b"]) == (1, 1, 1, 0)
    # the sums hold the two eligible market-weeks, in (week, market) order
    assert result.sums is not None
    sums = result.sums["M"]
    assert sums.market.tolist() == [1, 2]
    assert sums.week.tolist() == [W1, W1]
    m1, m2 = m_value(1, 10_010, 10_000), m_value(-1, 10_010, 10_040)
    row = sums_row(sums, W1, 1)
    assert row["cells"] == 1
    assert row["sum_w"] == 0.5
    assert row["sum_wd"] == pytest.approx(0.5 * (m1 - m2), **APPROX)
    assert (row["sum_clip_a"], row["s_star"]) == (pytest.approx(m1, **APPROX), 2.0)
    assert row["sum_clip_b"] == pytest.approx(m2, **APPROX)
    # market 2: units of class Z only: counted as defined, no cell, exact zeros in the two sums
    z1, z2 = m_value(1, 2_005, 2_000), m_value(-1, 2_005, 2_010)
    row = sums_row(sums, W1, 2)
    assert (row["cells"], row["sum_wd"], row["sum_w"], row["s_star"]) == (0, 0.0, 0.0, 3.0)
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (2, 0, 0, 0)
    assert row["sum_clip_a"] == pytest.approx(z1 + z2, **APPROX)
    assert row["sum_clip_b"] == 0.0
    # market 5 is not in the list: three Z or P units of leg M are counted outside it and nothing of it is clipped
    assert result.outside_eligible == {"M": 3, "T": 0}
    assert result.clipped == {("M", "Z"): 0, ("M", "P"): 0, ("T", "Z"): 0, ("T", "P"): 0}
    # leg T: every taker is of class OTHER, so no unit is of class Z or P and the sums have no row
    assert result.sums["T"].week.size == 0
    assert tally_row(tally, "T", W1, 1)["units_by_class"] == [0, 0, 0, 0, 7, 0]


# ---------------------------------------------------------------- coverage


def test_covered_counts_only_the_prints_defined_at_both_offsets_and_judged_prints_all_of_them(tmp_path: Path) -> None:
    # seven prints of market 1 in three clusters 200 s apart (every class OTHER, a reference is fresh for 5 s):
    # cluster 1: id 1 (+1) at 0, id 2 (-1) at 0.1 s, id 3 (+1) at 1.0 s. Cluster 2 at T2 = 200 s: id 21 (+1) at T2,
    # id 22 (-1) at T2 + 0.1 s, id 23 (+1) at T2 + 5.0 s. Cluster 3: id 31 (+1) at 400 s.
    # ids 1, 2, 21, 22: defined at +1 s (the two sides are there), not at -300 ms (nothing fresh before them): H only.
    # id 3: at -300 ms (u = 0.7 s) ids 1 and 2 are fresh, at +1 s (u = 2.0 s) id 3 and id 2: BOTH.
    # id 23: at -300 ms (u = T2 + 4.7 s) ids 21 and 22 are fresh, at +1 s (u = T2 + 6.0 s) id 22 is 5.9 s old: D_Z only.
    # id 31: at both offsets the side -1 is stale: NEITHER.
    plan = {1: 0, 2: 100_000, 3: S, 21: 200 * S, 22: 200 * S + 100_000, 23: 205 * S, 31: 400 * S}
    sides = {1: 1, 2: -1, 3: 1, 21: 1, 22: -1, 23: 1, 31: 1}
    fills = [fill(D1, i, B + x, 10_000 + i, side=sides[i]) for i, x in plan.items()]
    scenario = Scenario(tmp_path, fills)
    windows, _ = run_walk(scenario.root, scenario.days, scenario.config, scenario.types)
    assert len(windows) == 1
    units, ids = windows[0].m_units, windows[0].prints.id
    plus = units.queries[lock.H_US].defined
    minus = units.queries[-scenario.config.d_z_us].defined
    seen = {int(ids[p]): (bool(a), bool(b)) for p, a, b in zip(units.print_index, plus, minus, strict=True)}
    assert seen == {
        1: (True, False),
        2: (True, False),
        3: (True, True),
        21: (True, False),
        22: (True, False),
        23: (False, True),
        31: (False, False),
    }
    result = scenario.free()
    row = tally_row(result.tally, "M", W1, 1)
    assert (row["judged_prints"], row["covered"]) == (7, 1)
    assert sum(row["units_by_class"]) == 7


# ---------------------------------------------------------------- the classes of the units


def test_units_by_class_counts_every_judged_print_once_per_leg_and_never_the_null_before_span(
    tmp_path: Path,
) -> None:
    # six prints one second apart, the maker classes Z, P, PLUS, ADV, OTHER, Z and the taker classes Z, Z, P, PLUS, ADV,
    # OTHER. Each print has its own taker order id (id + 700,000), so there are six events. Both legs hold every class
    # but NULL_BEFORE_SPAN: [Z, P, PLUS, ADV, OTHER, NULL_BEFORE_SPAN] = [2, 1, 1, 1, 1, 0].
    makers = [FEE_Z, FEE_P, FEE_PLUS, FEE_ADV, FEE_OTHER, FEE_Z]
    takers = [FEE_Z, FEE_Z, FEE_P, FEE_PLUS, FEE_ADV, FEE_OTHER]
    fills = [
        fill(D1, k + 1, B + k * S, 10_000 + k, side=1 if k % 2 == 0 else -1, maker_fee=makers[k], taker_fee=takers[k])
        for k in range(6)
    ]
    result = Scenario(tmp_path, fills).free()
    m = tally_row(result.tally, "M", W1, 1)
    t = tally_row(result.tally, "T", W1, 1)
    assert m["units_by_class"] == [2, 1, 1, 1, 1, 0]
    assert t["units_by_class"] == [2, 1, 1, 1, 1, 0]
    assert sum(m["units_by_class"]) == m["judged_prints"] == 6
    assert sum(t["units_by_class"]) == 6


def test_the_return_free_pass_gives_no_sums_no_clipped_no_outside_count_and_no_jumps(tmp_path: Path) -> None:
    result = Scenario(tmp_path, [fill(D1, 1, B, 10_000, maker_fee=FEE_Z)]).free()
    assert result.sums is None
    assert result.clipped is None
    assert result.outside_eligible is None
    assert result.jumps is None
    assert result.tally.market_scope == "perp"


# ---------------------------------------------------------------- a reference-only file and an excluded month


def test_a_reference_only_file_serves_the_references_of_the_first_day_and_judges_no_unit(tmp_path: Path) -> None:
    # D0 is the Sunday before SPAN_FIRST: a reference-only file. Its prints id 3 (+1, 9,990) at D1 - 0.8 s and id 4 (-1,
    # 10,010) at D1 - 0.6 s are the references at -300 ms of the units at D1 00:00:00.00 to .01 s. The block of D1 (ids
    # 5 and 6, refs 10 and 11) is at the start of D1, so the four judged prints of D1 are all covered with D0 in the
    # list: the ids 5 and 6 through D0's prints, the ids 10 and 11 through the units 5 and 6.
    start = micros(D1)
    fills = [
        fill(D0, 3, start - 800_000, 9_990, side=1),
        fill(D0, 4, start - 600_000, 10_010, side=-1),
        *block(
            D1,
            start,
            ref_id=10,
            a=10_000,
            b=10_020,
            units=[(5, 0, 1, FEE_Z, 10_000), (6, 10, -1, FEE_P, 10_040)],
        ),
    ]
    scenario = Scenario(tmp_path, fills)
    assert scenario.days == [D0, D1]
    result = scenario.priced({(1, W1): 1.0})
    assert result.tally.week.tolist() == [W1]
    assert result.tally.market.tolist() == [1]
    row = tally_row(result.tally, "M", W1, 1)
    assert (row["judged_prints"], row["covered"]) == (4, 4)
    assert result.outside_eligible == {"M": 0, "T": 0}
    assert result.sums is not None
    m5, m6 = m_value(1, 10_010, 10_000), m_value(-1, 10_010, 10_040)
    sums = sums_row(result.sums["M"], W1, 1)
    assert sums["cells"] == 1
    assert sums["sum_wd"] == pytest.approx(0.5 * (m5 - m6), **APPROX)
    # the same files, with D0 left out of the day list: the ids 5 and 6 lose their reference at -300 ms
    alone = accumulate.run_pass(scenario.root, scenario.types, [D1], scenario.config)
    row = tally_row(alone.tally, "M", W1, 1)
    assert (row["judged_prints"], row["covered"]) == (4, 2)


def test_a_file_of_an_excluded_month_serves_references_and_judges_no_unit(tmp_path: Path) -> None:
    # 2025-08-31 (a Sunday, week of Monday 2025-08-25, judged) and 2025-09-01 (a Monday, month excluded). The units
    # id 1 (Z, +1, 10,000) at 23:59:59.5 and id 2 (P, -1, 10,050) at 23:59:59.7 of the 31st have their references at +1
    # s in the file of the 1st: id 3 (+1, 10,010) at 00:00:00.3 and id 4 (-1, 10,020) at 00:00:00.4, so mid = 10,015.
    # The prints 3 and 4 are in an excluded month and are no unit of any count.
    aug, sep = dt.date(2025, 8, 31), dt.date(2025, 9, 1)
    week = day_number(dt.date(2025, 8, 25))
    fills = [
        fill(aug, 1, micros(aug, 23, 59, 59, 500_000), 10_000, side=1, maker_fee=FEE_Z),
        fill(aug, 2, micros(aug, 23, 59, 59, 700_000), 10_050, side=-1, maker_fee=FEE_P),
        fill(sep, 3, micros(sep, 0, 0, 0, 300_000), 10_010, side=1),
        fill(sep, 4, micros(sep, 0, 0, 0, 400_000), 10_020, side=-1),
    ]
    scenario = Scenario(tmp_path, fills, excluded_months=("2025-09",))
    assert scenario.days == [aug, sep]
    result = scenario.priced({(1, week): 1.0})
    assert result.tally.week.tolist() == [week]
    row = tally_row(result.tally, "M", week, 1)
    assert (row["judged_prints"], row["covered"], row["cells"], row["w_sum"]) == (2, 0, 1, 0.5)
    assert row["units_by_class"] == [1, 1, 0, 0, 0, 0]
    assert result.sums is not None
    m1, m2 = m_value(1, 10_015, 10_000), m_value(-1, 10_015, 10_050)
    assert abs(m1 - m2) >= 1
    sums = sums_row(result.sums["M"], week, 1)
    assert sums["sum_wd"] == pytest.approx(0.5 * (m1 - m2), **APPROX)
    assert (sums["n_def_a"], sums["n_def_b"], sums["n_undef_a"], sums["n_undef_b"]) == (1, 1, 0, 0)


# ---------------------------------------------------------------- the scope "other"


def test_the_scope_other_counts_the_other_markets_with_the_same_coverage_and_never_a_perp(tmp_path: Path) -> None:
    # market 3 is spot: a block with a Z unit and a P unit and its two references. A perp print of market 1 in the same
    # file is left out of the scope.
    fills = [
        *block(
            D1,
            B,
            ref_id=10,
            a=10_000,
            b=10_020,
            units=[(1, 0, 1, FEE_Z, 10_000), (2, 10, -1, FEE_P, 10_040)],
            market=3,
        ),
        fill(D1, 90, B, 10_000, market=1, maker_fee=FEE_Z),
    ]
    result = Scenario(tmp_path, fills, market_scope="other").free()
    assert result.tally.market_scope == "other"
    assert result.tally.market.tolist() == [3]
    row = tally_row(result.tally, "M", W1, 3)
    assert (row["judged_prints"], row["covered"], row["cells"], row["w_sum"]) == (4, 2, 1, 0.5)
    assert row["units_by_class"] == [1, 1, 0, 0, 2, 0]
    assert result.sums is None


# ---------------------------------------------------------------- the two passes agree


def _three_day_scenario(tmp_path: Path) -> Scenario:
    fills = []
    for day, base, a, b, z_price, p_price in (
        (D1, 100, 10_000, 10_020, 10_000, 10_030),
        (D2, 200, 20_000, 20_040, 20_020, 20_060),
        (D3, 300, 30_000, 30_060, 30_000, 30_150),
    ):
        fills += block(
            day,
            micros(day, 12),
            ref_id=base + 10,
            a=a,
            b=b,
            units=[(base + 1, 0, 1, FEE_Z, z_price), (base + 2, 10, -1, FEE_P, p_price)],
        )
        fills += block(
            day,
            micros(day, 13),
            ref_id=base + 20,
            a=a,
            b=b,
            units=[(base + 3, 0, 1, FEE_P, z_price), (base + 4, 10, -1, FEE_Z, p_price)],
            market=2,
        )
    return Scenario(tmp_path, fills)


def test_the_return_free_tally_is_byte_equal_to_the_tally_of_the_priced_pass(tmp_path: Path) -> None:
    scenario = _three_day_scenario(tmp_path)
    free = scenario.free()
    priced = scenario.priced({(1, W1): 1.0, (2, W1): 1.0})
    assert_same_arrays(tally_arrays(free.tally), tally_arrays(priced.tally))
    assert free.tally.market_scope == priced.tally.market_scope


def test_the_cells_and_weights_of_the_sums_are_the_tally_rows_of_the_eligible_market_weeks(tmp_path: Path) -> None:
    scenario = _three_day_scenario(tmp_path)
    result = scenario.priced({(1, W1): 1.0, (2, W1): 1.0})
    assert result.sums is not None
    for leg in ("M", "T"):
        sums = result.sums[leg]
        for market in sums.market.tolist():
            row = sums_row(sums, W1, market)
            tally = tally_row(result.tally, leg, W1, market)
            # byte for byte: the one-element arrays of the two results, extracted by their row
            at_sums = sums.market.tolist().index(market)
            at_tally = [
                i
                for i, (w, m) in enumerate(zip(result.tally.week.tolist(), result.tally.market.tolist(), strict=True))
                if (w, m) == (W1, market)
            ][0]
            assert same_array(sums.cells[at_sums : at_sums + 1], result.tally.legs[leg].cells[at_tally : at_tally + 1])
            assert same_array(sums.sum_w[at_sums : at_sums + 1], result.tally.legs[leg].w_sum[at_tally : at_tally + 1])
            assert (row["n_def_a"], row["n_def_b"]) == (tally["n_def_a"], tally["n_def_b"])
            assert (row["n_undef_a"], row["n_undef_b"]) == (tally["n_undef_a"], tally["n_undef_b"])
    assert result.sums["M"].market.tolist() == [1, 2]
    assert sums_row(result.sums["M"], W1, 1)["cells"] == 3


def test_two_priced_passes_over_the_same_files_are_byte_equal_everywhere(tmp_path: Path) -> None:
    scenario = _three_day_scenario(tmp_path)
    eligible = {(1, W1): 1.0, (2, W1): 1.0}
    first, second = scenario.priced(eligible), scenario.priced(eligible)
    assert_same_arrays(tally_arrays(first.tally), tally_arrays(second.tally))
    assert first.sums is not None and second.sums is not None
    for leg in ("M", "T"):
        assert_same_arrays(sums_arrays(first.sums[leg]), sums_arrays(second.sums[leg]))
    assert first.clipped == second.clipped
    assert first.outside_eligible == second.outside_eligible
    assert first.jumps == second.jumps
    assert first.complete == second.complete
