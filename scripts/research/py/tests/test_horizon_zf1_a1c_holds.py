"""Tests of horizon.zf1.accumulate, Part A1c, part 7: class P at the hold of each unit's own taker fee value (rule 6 of
lock draft 25), by hand.

THE FIXTURE. The sets file holds two taker keys of class P: "20" with the hold 140 ms and "21" with the hold 250 ms (a
config checks that its keys are the taker `P` keys of its sets, not that they are the keys of rule 6, so the numbers of
the references of `t_event` serve). The references of `t_event` (see the A1c support module) give these mids for an
event at `x`: -1 microsecond 10,022 (`MID_NEAR`), -140 ms 10,016 (`MID_140`), -250 ms 10,011 (the same prints as -300
ms, `MID_300`), -280 ms 10,011, -300 ms 10,011, -500 ms 10,002 and -600 ms 10,002 (`MID_600`). Every expected value is
computed in the test from the fixture's own numbers with `g_value` and compared with `pytest.approx(rel=1e-12)`. No
test could be run where this file was written: the lead runs them.

The two class P events of `_fixture` sit in different market-week rows (the key "20" on market 1, the key "21" on market
2), each with a Z event of its own, so each row holds one cell and a swap of the two holds changes an asserted figure.
The last test (the rule 6 keys "196", "200" and "280") builds its own references, because the six prints of `t_event`
give the same mid at 140, 150 and 200 ms.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import accumulate, checks, estimate, fields, report, skeleton
from tests.test_horizon_zf1_a0_support import DEFAULT_SETS, SPAN_FIRST, write_sets
from tests.test_horizon_zf1_a1_skeleton_support import ACCOUNT, TYPES
from tests.test_horizon_zf1_a1b_support import (
    D1,
    FEE_Z,
    W1,
    B,
    S,
    Scenario,
    fill,
    g_value,
    sums_row,
    tally_row,
)
from tests.test_horizon_zf1_a1c_support import (
    APPROX,
    MID_140,
    MID_300,
    MID_600,
    MID_NEAR,
    AmountBook,
    Ids,
    run_with,
    spec,
    t_event,
    view_row,
)

ELIGIBLE = {(1, W1): 1.0}
ELIGIBLE_TWO = {(1, W1): 1.0, (2, W1): 1.0}
Z, P = fields.Z, fields.P
OWN, TWICE = accumulate.OWN_P_HOLD, accumulate.OWN_P_HOLD_TWICE
HOLDS = (("20", 140_000), ("21", 250_000))
EXTRAS = (-1, -280_000, -500_000, -600_000)


def two_hold_overrides(tmp_path: Path) -> dict[str, Any]:
    content = {**DEFAULT_SETS, "taker": {"P": ["20", "21"], "PLUS": ["50"], "ADV": ["7"]}}
    setup = checks.field_setup(write_sets(tmp_path, content, name="sets_two_holds.json"), SPAN_FIRST, "us")
    return {"setup": setup, "d_p_by_fee": HOLDS, "extra_t_offsets_us": EXTRAS}


def _fixture(tmp_path: Path) -> Scenario:
    """One day, two markets, one cell each: a Z buy at B + 10 s (10,030) and a P sell at B + 30 s (10,005), the P sell
    of market 1 with the key "20" and the one of market 2 with the key "21", each event with the six references of
    `t_event`. The two P events are in different (week, market) rows, so their holds are read apart."""
    ids = Ids()
    fills = []
    for market, p_fee in ((1, 20), (2, 21)):
        for x, price, side, fee in ((B + 10 * S, 10_030, 1, FEE_Z), (B + 30 * S, 10_005, -1, p_fee)):
            fills += t_event(ids, D1, x, price=price, side=side, fee=fee, market=market)[0]
    return Scenario(tmp_path, fills, **two_hold_overrides(tmp_path))


def test_the_judged_value_of_class_p_is_read_at_the_hold_of_its_own_fee_value(tmp_path: Path) -> None:
    scenario = _fixture(tmp_path)
    specs = [
        spec("own", classes=(Z, P), offsets=(-300_000, OWN)),
        spec("level_p", kind=estimate.KIND_LEVEL, classes=(P,), offsets=(OWN,), hist=True),
        spec("level_p_twice", kind=estimate.KIND_LEVEL, classes=(P,), offsets=(TWICE,)),
    ]
    result = run_with(scenario, ELIGIBLE_TWO, AmountBook(scenario.prices), specs=specs)
    g_z = g_value(1, 10_030, MID_300)
    g_20 = g_value(-1, 10_005, MID_140)  # the key "20" (market 1): 140 ms, mid 10,016
    g_21 = g_value(-1, 10_005, MID_300)  # the key "21" (market 2): 250 ms, mid 10,011
    assert abs(g_20 - g_21) > 4  # the two holds read different references, so the test can tell them apart
    assert result.sums is not None
    for market, g_p in ((1, g_20), (2, g_21)):
        row = view_row(result, "own", W1, market)
        # one cell: one Z and one P unit, w = 1 x 1 / 2
        assert (row["cells"], row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (1, 1, 1, 0, 0)
        assert row["sum_w"] == pytest.approx(0.5, **APPROX)
        assert row["sum_clip_a"] == pytest.approx(g_z, **APPROX)
        assert row["sum_clip_b"] == pytest.approx(g_p, **APPROX)
        assert row["sum_wd"] == pytest.approx(0.5 * (g_z - g_p), **APPROX)
        # the judged leg T row, which `_count` reads through the same resolution, is the same row field by field
        judged = sums_row(result.sums["T"], W1, market)
        assert judged["cells"] == 1 and (judged["n_def_a"], judged["n_def_b"]) == (1, 1)
        assert (judged["n_undef_a"], judged["n_undef_b"]) == (0, 0)
        assert judged["sum_w"] == pytest.approx(0.5, **APPROX)
        assert judged["sum_wd"] == pytest.approx(0.5 * (g_z - g_p), **APPROX)
        assert judged["sum_clip_a"] == pytest.approx(g_z, **APPROX)
        assert judged["sum_clip_b"] == pytest.approx(g_p, **APPROX)
        for name, value in judged.items():
            assert row[name] == value, name
    # the level of class P holds the same value in each row, the histogram holds both units
    for market, g_p in ((1, g_20), (2, g_21)):
        level = view_row(result, "level_p", W1, market)
        assert level["sum_clip_a"] == pytest.approx(g_p, **APPROX)
        assert (level["n_def_a"], level["n_undef_a"]) == (1, 0)
    assert result.views is not None
    (hist,) = result.views["level_p"].hist
    assert hist is not None and hist.counts.sum() == 2
    # twice the hold: -280 ms for the key "20" and -500 ms for the key "21", the mids 10,011 and 10,002
    twice_1 = view_row(result, "level_p_twice", W1, 1)
    twice_2 = view_row(result, "level_p_twice", W1, 2)
    assert twice_1["sum_clip_a"] == pytest.approx(g_value(-1, 10_005, MID_300), **APPROX)
    assert twice_2["sum_clip_a"] == pytest.approx(g_value(-1, 10_005, MID_600), **APPROX)


def test_the_window_before_the_hold_and_the_drift_use_each_events_own_hold(tmp_path: Path) -> None:
    scenario = _fixture(tmp_path)
    specs = [
        spec(
            "before_hold",
            classes=(Z, P),
            value=accumulate.VALUE_TWO_REF,
            offsets=((-300_000, -600_000), (OWN, TWICE)),
        ),
        spec(
            "drift",
            classes=(Z, P),
            value=accumulate.VALUE_TWO_REF,
            offsets=((-1, -300_000), (-1, OWN)),
        ),
    ]
    result = run_with(scenario, ELIGIBLE_TWO, AmountBook(scenario.prices), specs=specs)
    # before the hold: -D then -2 x D for Z, -h then -2 x h for each P event (-140 and -280 ms, -250 and -500 ms)
    v_z = g_value(1, MID_300, MID_600)
    v_20 = g_value(-1, MID_140, MID_300)
    v_21 = g_value(-1, MID_300, MID_600)
    # the drift: the reference at -1 microsecond against the one at -D (Z) and at each event's own hold (P)
    d_z = g_value(1, MID_NEAR, MID_300)
    d_20 = g_value(-1, MID_NEAR, MID_140)
    d_21 = g_value(-1, MID_NEAR, MID_300)
    for market, v_p, d_p in ((1, v_20, d_20), (2, v_21, d_21)):
        row = view_row(result, "before_hold", W1, market)
        assert (row["cells"], row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (1, 1, 1, 0, 0)
        assert row["sum_clip_a"] == pytest.approx(v_z, **APPROX)
        assert row["sum_clip_b"] == pytest.approx(v_p, **APPROX)
        row = view_row(result, "drift", W1, market)
        assert (row["cells"], row["n_def_a"], row["n_def_b"]) == (1, 1, 1)
        assert row["sum_clip_a"] == pytest.approx(d_z, **APPROX)
        assert row["sum_clip_b"] == pytest.approx(d_p, **APPROX)


def test_a_unit_undefined_at_its_own_hold_is_counted_undefined_and_adds_no_weight(tmp_path: Path) -> None:
    """A Z buy with the six references, and a P sell of the key "21" (hold 250 ms) whose only references are a +1 print
    at x - 300 ms and a -1 print at x - 200 ms. At -250 ms the -1 side has no print yet (undefined). At -140 ms both
    sides have one (defined), so the same unit read at 140 ms enters a cell."""
    ids = Ids()
    fills = t_event(ids, D1, B + 10 * S, price=10_030, side=1, fee=FEE_Z)[0]
    x = B + 30 * S
    first = ids.take(2)
    fills += [fill(D1, first, x - 300_000, 10_000, side=1), fill(D1, first + 1, x - 200_000, 10_004, side=-1)]
    fills += t_event(ids, D1, x, price=10_005, side=-1, fee=21, refs=False)[0]
    scenario = Scenario(tmp_path, fills, **two_hold_overrides(tmp_path))
    specs = [
        spec("own", classes=(Z, P), offsets=(-300_000, OWN)),
        spec("at_140", classes=(Z, P), offsets=(-300_000, -140_000)),
    ]
    result = run_with(scenario, ELIGIBLE, AmountBook(scenario.prices), specs=specs)
    row = view_row(result, "own", W1, 1)
    assert (row["cells"], row["sum_w"], row["sum_wd"]) == (0, 0.0, 0.0)
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (1, 0, 0, 1)
    row = view_row(result, "at_140", W1, 1)
    assert (row["cells"], row["sum_w"]) == (1, 0.5)
    assert (row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (1, 1, 0, 0)
    # the judged tally reads class P at its own hold: the unit is undefined, there is no cell and no weight
    tally = tally_row(result.tally, "T", W1, 1)
    assert (tally["n_undef_b"], tally["n_def_b"], tally["cells"], tally["w_sum"]) == (1, 0, 0, 0.0)


def _refuse(scenario: Scenario, specs: list[accumulate.ViewSpec]) -> str:
    def never_asked(day: object) -> Any:
        raise AssertionError("the price source was asked before a refusal")

    with pytest.raises(ValueError) as caught:
        accumulate.run_pass(
            scenario.root / "missing",
            scenario.types,
            scenario.days,
            scenario.config,
            eligible=ELIGIBLE,
            source=never_asked,
            specs=specs,
        )
    text = str(caught.value)
    assert not any(ch.isdigit() for ch in text), text
    return text


def test_a_hold_offset_is_refused_in_leg_m_in_a_class_z_slot_or_with_other_times(tmp_path: Path) -> None:
    ids = Ids()
    fills = t_event(ids, D1, B + 10 * S, price=10_030, side=1, fee=FEE_Z)[0]
    scenario = Scenario(
        tmp_path,
        fills,
        account_index=np.array([ACCOUNT + 1, ACCOUNT + 2], dtype=np.int64),
        **two_hold_overrides(tmp_path),
    )
    in_leg_m = spec("m", "M", classes=(Z, P), offsets=(OWN, OWN))
    assert "HoldOffset applies to leg T only" in _refuse(scenario, [in_leg_m])
    in_a_z_slot = spec("z", classes=(Z, P), offsets=(OWN, OWN))
    assert "HoldOffset applies to a class P slot only" in _refuse(scenario, [in_a_z_slot])
    three = spec("three", classes=(Z, P), offsets=(-300_000, accumulate.HoldOffset(3)))
    assert "HoldOffset must take the hold once or twice" in _refuse(scenario, [three])
    # `times` is a plain int: a numpy integer of the same value is refused too (Codex 7)
    numpy_once = accumulate.HoldOffset(np.uint8(1))  # type: ignore[arg-type]
    numpy_times = spec("numpy_times", classes=(Z, P), offsets=(-300_000, numpy_once))
    assert "HoldOffset must take the hold once or twice" in _refuse(scenario, [numpy_times])
    # the near end of a pair must be later than the far end for every hold
    swapped = spec(
        "swapped", classes=(Z, P), value=accumulate.VALUE_TWO_REF, offsets=((-300_000, -600_000), (TWICE, OWN))
    )
    assert "near reference must be the later clock" in _refuse(scenario, [swapped])
    # an expanded offset that the skeleton does not build is refused: this config has no -280 ms and no -500 ms
    (tmp_path / "bare").mkdir()
    bare = Scenario(tmp_path / "bare", fills, **{**two_hold_overrides(tmp_path), "extra_t_offsets_us": ()})
    unbuilt = spec("unbuilt", kind=estimate.KIND_LEVEL, classes=(P,), offsets=(TWICE,))
    assert "an offset that the skeleton does not build" in _refuse(bare, [unbuilt])


def test_the_hold_offset_is_frozen_and_the_reachable_offsets_are_the_minus_of_each_distinct_hold() -> None:
    assert accumulate.reachable_offsets(OWN, HOLDS) == (-250_000, -140_000)
    assert accumulate.reachable_offsets(TWICE, HOLDS) == (-500_000, -280_000)
    assert accumulate.reachable_offsets(-1, HOLDS) == (-1,)
    # "200" and "210" share the hold 150 ms: one offset
    shared = (("200", 150_000), ("210", 150_000), ("196", 140_000))
    assert accumulate.reachable_offsets(OWN, shared) == (-150_000, -140_000)
    with pytest.raises(dataclasses.FrozenInstanceError):
        OWN.times = 2  # type: ignore[misc]


# ---------------------------------------------------------------- the keys of rule 6: "196", "200" and "280"

# The references of an event at `x`, one rung per query: `(query in ms before x, price of the +1 print, price of the -1
# print)`. The +1 print of a rung sits 5 ms before its query and the -1 print 1 ms before that, so the last print of
# each side at or before `x - query` is the one of its own rung, and no query reads the rung of another. The mid of a
# rung is the mean of its two prices.
LADDER = (
    (140, 10_020, 10_012),
    (150, 10_024, 10_018),
    (200, 10_040, 10_030),
    (280, 10_030, 10_024),
    (300, 10_010, 10_012),
    (400, 10_044, 10_038),
    (600, 10_000, 10_004),
)
MID_OF = {query: (pos + neg) / 2 for query, pos, neg in LADDER}
RULE6_KEYS = ("196", "200", "280")
RULE6_HOLDS = {"196": 140_000, "200": 150_000, "280": 200_000}
ELIGIBLE_THREE = {(1, W1): 1.0, (2, W1): 1.0, (3, W1): 1.0}


def _ladder(ids: Ids, x: int, market: int) -> list[Any]:
    first = ids.take(2 * len(LADDER))
    out = []
    for k, (query, pos, neg) in enumerate(LADDER):
        age = query * 1000 + 5_000
        out.append(fill(D1, first + 2 * k, x - age, pos, market=market, side=1))
        out.append(fill(D1, first + 2 * k + 1, x - age - 1_000, neg, market=market, side=-1))
    return out


def test_the_keys_of_rule_6_are_read_at_their_own_holds_and_the_doubled_hold_of_200_is_the_query_at_d_z(
    tmp_path: Path,
) -> None:
    """Three markets, one cell each: a Z buy at B + 10 s (10,030) and a P sell at B + 30 s (10,005) whose taker fee
    value is "196" (market 1), "200" (market 2) or "280" (market 3). Their holds are 140, 150 and 200 ms (rule 6), the
    doubled holds 280, 300 and 400 ms. The far end of the key "200" in `T.before_hold` is the query at -D_Z, the one
    that class Z uses as its near end."""
    ids = Ids()
    fills = []
    for market, key in zip((1, 2, 3), RULE6_KEYS, strict=True):
        for x, price, side, fee in ((B + 10 * S, 10_030, 1, FEE_Z), (B + 30 * S, 10_005, -1, int(key))):
            fills += _ladder(ids, x, market)
            fills += t_event(ids, D1, x, price=price, side=side, fee=fee, market=market, refs=False)[0]
    pairs = skeleton.d_p_pairs(RULE6_HOLDS)
    specs = [
        spec("own", classes=(Z, P), offsets=(-300_000, OWN)),
        spec(
            "before_hold",
            classes=(Z, P),
            value=accumulate.VALUE_TWO_REF,
            offsets=((-300_000, -600_000), (OWN, TWICE)),
        ),
    ]
    _extra_m, extras = report.view_offsets(specs, d_z_us=300_000, d_p_by_fee=pairs)
    assert extras == (-600_000, -400_000, -280_000)
    content = {**DEFAULT_SETS, "taker": {"P": list(RULE6_KEYS), "PLUS": ["50"], "ADV": ["7"]}}
    setup = checks.field_setup(write_sets(tmp_path, content, name="sets_rule6.json"), SPAN_FIRST, "us")
    scenario = Scenario(
        tmp_path,
        fills,
        types={**TYPES, 3: "perp"},
        setup=setup,
        d_p_by_fee=pairs,
        extra_t_offsets_us=extras,
    )
    result = run_with(scenario, ELIGIBLE_THREE, AmountBook(scenario.prices), specs=specs)
    assert result.sums is not None
    g_z = g_value(1, 10_030, MID_OF[300])
    v_z = g_value(1, MID_OF[300], MID_OF[600])
    judged_values = []
    for market, key in zip((1, 2, 3), RULE6_KEYS, strict=True):
        hold_ms = RULE6_HOLDS[key] // 1000
        g_p = g_value(-1, 10_005, MID_OF[hold_ms])  # the judged value, read at -h
        v_p = g_value(-1, MID_OF[hold_ms], MID_OF[2 * hold_ms])  # near end -h, far end -2h
        judged_values.append(g_p)
        row = view_row(result, "own", W1, market)
        assert (row["cells"], row["n_def_a"], row["n_def_b"], row["n_undef_a"], row["n_undef_b"]) == (1, 1, 1, 0, 0)
        assert row["sum_clip_a"] == pytest.approx(g_z, **APPROX)
        assert row["sum_clip_b"] == pytest.approx(g_p, **APPROX)
        assert row["sum_wd"] == pytest.approx(0.5 * (g_z - g_p), **APPROX)
        # the judged leg T row is the same row
        judged = sums_row(result.sums["T"], W1, market)
        for name, value in judged.items():
            assert row[name] == value, name
        before = view_row(result, "before_hold", W1, market)
        assert (before["cells"], before["n_def_a"], before["n_def_b"]) == (1, 1, 1)
        assert before["sum_clip_a"] == pytest.approx(v_z, **APPROX)
        assert before["sum_clip_b"] == pytest.approx(v_p, **APPROX)
    # the three judged values differ, so no key is read at the hold of another
    assert len({round(value, 6) for value in judged_values}) == 3
    # the offsets the hold map reads: -140, -150 and -200 ms, then -280, -300 (= -D_Z) and -400 ms
    assert accumulate.reachable_offsets(OWN, pairs) == (-200_000, -150_000, -140_000)
    assert accumulate.reachable_offsets(TWICE, pairs) == (-400_000, -300_000, -280_000)
