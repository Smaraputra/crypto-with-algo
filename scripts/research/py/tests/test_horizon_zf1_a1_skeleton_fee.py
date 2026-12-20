"""Tests of horizon.zf1.skeleton, rule 6 of lock draft 25: the hold of a taker event of class P comes from the taker fee
value of its first-match print (the print with the smallest id), by hand. Every expected value is written out.

THE SETS. The taker class P holds four fee values, "196" (hold 140 ms), "200" (150 ms), "210" (150 ms, the same hold as
"200") and "280" (200 ms). A config checks only that the keys of its hold map are the taker P keys of its sets, so the
holds are those of rule 6 without the lock being filled. The pairs are stored sorted by key, so the positions are 0 for
"196", 1 for "200", 2 for "210" and 3 for "280".
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import checks, fields, lock, skeleton
from tests.test_horizon_zf1_a0_support import DEFAULT_SETS, SPAN_FIRST, write_sets
from tests.test_horizon_zf1_a1_skeleton_support import make_config, micros, pr, run_walk, write_files
from tests.test_horizon_zf1_a1b_support import D1

B = micros(D1, 12)
S = 1_000_000
HOLDS = {"196": 140_000, "200": 150_000, "210": 150_000, "280": 200_000}
SETS = {**DEFAULT_SETS, "taker": {"P": list(HOLDS), "PLUS": ["50"], "ADV": ["7"]}}
Z_FEE, PLUS_FEE, ADV_FEE, OTHER_FEE = 0, 50, 7, 99


def rule6_config(tmp_path: Path) -> skeleton.SkeletonConfig:
    setup = checks.field_setup(write_sets(tmp_path, SETS, name="sets_rule6.json"), SPAN_FIRST, "us")
    return make_config(tmp_path, setup=setup, d_p_by_fee=skeleton.d_p_pairs(HOLDS))


def walk_one(tmp_path: Path, rows: list[dict[str, Any]]) -> tuple[skeleton.Window, skeleton.SkeletonCounts]:
    write_files(tmp_path / "archive", {D1: rows})
    [window], counts = run_walk(tmp_path / "archive", [D1], rule6_config(tmp_path))
    return window, counts


def test_each_print_carries_the_position_of_its_taker_fee_key_and_other_classes_carry_minus_one(tmp_path: Path) -> None:
    fees = [196, 200, 210, 280, Z_FEE, PLUS_FEE, ADV_FEE, OTHER_FEE]
    rows = [pr(D1, i + 1, B + i * S, taker_fee=fee) for i, fee in enumerate(fees)]
    window, _ = walk_one(tmp_path, rows)
    assert window.prints.taker_fee_p.dtype == np.int8
    assert window.prints.taker_fee_p.tolist() == [0, 1, 2, 3, -1, -1, -1, -1]


def test_a_unit_holds_the_position_and_the_hold_of_the_fee_key_of_its_event_and_zero_for_other_classes(
    tmp_path: Path,
) -> None:
    fees = [196, 200, 210, 280, Z_FEE, PLUS_FEE, ADV_FEE, OTHER_FEE]
    rows = [pr(D1, i + 1, B + i * S, taker_fee=fee) for i, fee in enumerate(fees)]
    window, counts = walk_one(tmp_path, rows)
    t = window.t_units
    assert t.fee_p.tolist() == [0, 1, 2, 3, -1, -1, -1, -1]
    assert t.hold_p.tolist() == [140_000, 150_000, 150_000, 200_000, 0, 0, 0, 0]
    assert t.hold_p.dtype == skeleton.T_HOLD_P_DTYPE
    assert t.fee_p.dtype == skeleton.PRINT_DTYPES["taker_fee_p"]
    # the four events of class P are judged: one each, by the fee key of the first-match print
    result = counts.as_dict()
    assert result["events_p_by_fee"] == {"2025-01": {"196": 1, "200": 1, "210": 1, "280": 1}}
    assert result["events_p_fee_mixed"] == {}
    assert result["events_mixed"] == {}


def test_the_references_of_leg_t_are_asked_at_d_z_and_at_each_distinct_hold_once(tmp_path: Path) -> None:
    window, _ = walk_one(tmp_path, [pr(D1, 1, B, taker_fee=196)])
    # "200" and "210" share 150 ms, so there are three distinct holds and four offsets, not five
    assert sorted(window.t_units.queries) == [-300_000, -200_000, -150_000, -140_000]
    assert sorted(window.m_units.queries) == [-300_000, 1_000_000]
    assert sorted(skeleton.p_holds_us(rule6_config(tmp_path)).tolist()) == [140_000, 150_000, 150_000, 200_000]


def test_the_references_of_leg_t_cover_the_nine_keys_of_rule_6_with_eight_distinct_holds(tmp_path: Path) -> None:
    # gate 275 edit 3: the nine keys of `lock.D_P_RULE6_US` ("200" and "210" share 150 ms), each query built once
    sets = {**DEFAULT_SETS, "taker": {"P": list(lock.D_P_RULE6_US), "PLUS": ["50"], "ADV": ["7"]}}
    setup = checks.field_setup(write_sets(tmp_path, sets, name="sets_nine.json"), SPAN_FIRST, "us")
    config = make_config(tmp_path, setup=setup, d_p_by_fee=skeleton.d_p_pairs(lock.D_P_RULE6_US))
    write_files(tmp_path / "archive", {D1: [pr(D1, 1, B, taker_fee=196)]})
    [window], _ = run_walk(tmp_path / "archive", [D1], config)
    assert sorted(window.t_units.queries) == [
        -300_000,
        -200_000,
        -195_000,
        -190_000,
        -180_000,
        -170_000,
        -160_000,
        -150_000,
        -140_000,
    ]
    assert sorted(skeleton.p_holds_us(config).tolist()) == [
        140_000,
        150_000,
        150_000,
        160_000,
        170_000,
        180_000,
        190_000,
        195_000,
        200_000,
    ]


def test_the_hold_of_an_event_is_taken_from_its_first_match_print_even_when_a_later_print_has_another_key(
    tmp_path: Path,
) -> None:
    # ids 1, 2 and 3 are one event (one taker, one order, one clock): the smallest id carries "280", then "196", "280"
    rows = [
        pr(D1, 1, B, order=50, taker_fee=280),
        pr(D1, 2, B, order=50, taker_fee=196),
        pr(D1, 3, B, order=50, taker_fee=280),
    ]
    window, counts = walk_one(tmp_path, rows)
    t = window.t_units
    assert len(t) == 1
    assert t.fee_p.tolist() == [3] and t.hold_p.tolist() == [200_000]
    assert t.cls.tolist() == [fields.P]
    result = counts.as_dict()
    assert result["events_p_by_fee"] == {"2025-01": {"280": 1}}
    assert result["events_p_fee_mixed"] == {"2025-01": 1}
    # one class P throughout: not a mixed event of rule 6's class count
    assert result["events_mixed"] == {}


def test_an_event_that_starts_with_the_smaller_id_of_the_other_key_takes_that_key(tmp_path: Path) -> None:
    rows = [
        pr(D1, 1, B, order=50, taker_fee=196),
        pr(D1, 2, B, order=50, taker_fee=280),
    ]
    window, counts = walk_one(tmp_path, rows)
    assert window.t_units.fee_p.tolist() == [0] and window.t_units.hold_p.tolist() == [140_000]
    assert counts.as_dict()["events_p_by_fee"] == {"2025-01": {"196": 1}}
    assert counts.as_dict()["events_p_fee_mixed"] == {"2025-01": 1}


def test_two_prints_with_the_same_key_make_no_fee_mixed_event(tmp_path: Path) -> None:
    rows = [pr(D1, 1, B, order=50, taker_fee=200), pr(D1, 2, B, order=50, taker_fee=200)]
    window, counts = walk_one(tmp_path, rows)
    assert window.t_units.hold_p.tolist() == [150_000]
    result = counts.as_dict()
    assert result["events_p_by_fee"] == {"2025-01": {"200": 1}}
    assert result["events_p_fee_mixed"] == {}


def test_two_keys_that_share_a_hold_are_still_two_fee_keys(tmp_path: Path) -> None:
    # "200" and "210" both hold 150 ms, but the event carries two fee keys: it is fee-mixed and takes the hold of "200"
    rows = [pr(D1, 1, B, order=50, taker_fee=200), pr(D1, 2, B, order=50, taker_fee=210)]
    window, counts = walk_one(tmp_path, rows)
    assert window.t_units.hold_p.tolist() == [150_000]
    assert counts.as_dict()["events_p_fee_mixed"] == {"2025-01": 1}


def test_an_event_whose_first_print_is_not_of_class_p_has_no_hold_and_is_counted_as_a_mixed_class(
    tmp_path: Path,
) -> None:
    # ids 1 (Z) and 2 (class P): the event is of class Z, its hold is 0 (undefined), it is not a fee-mixed event of P
    rows = [pr(D1, 1, B, order=50, taker_fee=Z_FEE), pr(D1, 2, B, order=50, taker_fee=196)]
    window, counts = walk_one(tmp_path, rows)
    t = window.t_units
    assert t.cls.tolist() == [0]
    assert t.fee_p.tolist() == [-1] and t.hold_p.tolist() == [0]
    result = counts.as_dict()
    assert result["events_mixed"] == {"2025-01": {"both": 0, "class": 1, "side": 0}}
    assert result["events_p_by_fee"] == {}
    assert result["events_p_fee_mixed"] == {}


def test_an_event_that_starts_with_class_z_and_holds_two_keys_of_p_is_counted_fee_mixed_though_it_has_no_hold(
    tmp_path: Path,
) -> None:
    # CHOICE of the module: the fee-mixed count is of the events that carry two or more keys of class P, whatever the
    # class of the first print
    rows = [
        pr(D1, 1, B, order=50, taker_fee=Z_FEE),
        pr(D1, 2, B, order=50, taker_fee=196),
        pr(D1, 3, B, order=50, taker_fee=280),
    ]
    window, counts = walk_one(tmp_path, rows)
    assert window.t_units.hold_p.tolist() == [0]
    result = counts.as_dict()
    assert result["events_p_by_fee"] == {}
    assert result["events_p_fee_mixed"] == {"2025-01": 1}


def test_the_p_counts_hold_the_judged_events_of_the_file_only(tmp_path: Path) -> None:
    # an event on the day before the first judged day is not judged: no count for it
    d0 = D1 - dt.timedelta(days=1)  # the reference-only day before SPAN_FIRST
    write_files(
        tmp_path / "archive",
        {
            d0: [pr(d0, 1, micros(d0, 12), order=50, taker_fee=196)],
            D1: [pr(D1, 2, B, order=50, taker_fee=200)],
        },
    )
    windows, counts = run_walk(tmp_path / "archive", [d0, D1], rule6_config(tmp_path))
    assert [len(w.t_units) for w in windows] == [1, 1]
    assert windows[0].t_units.hold_p.tolist() == [140_000]
    assert counts.as_dict()["events_p_by_fee"] == {"2025-01": {"200": 1}}


def test_a_class_and_a_hold_that_disagree_stop_the_read_and_name_only_a_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_position(keys: Any, index: np.ndarray, pairs: Any) -> np.ndarray:
        return np.full(len(index), -1, dtype=np.int8)

    monkeypatch.setattr(skeleton, "_fee_positions", no_position)
    write_files(tmp_path / "archive", {D1: [pr(D1, 1, B, taker_fee=196)]})
    with pytest.raises(skeleton.DataError, match=r"1 print\(s\) whose taker fee class and taker fee hold disagree"):
        run_walk(tmp_path / "archive", [D1], rule6_config(tmp_path))


def test_the_counts_are_json_ready_and_hold_no_account_id(tmp_path: Path) -> None:
    rows = [pr(D1, 1, B, order=50, taker_fee=280), pr(D1, 2, B, order=50, taker_fee=196)]
    _, counts = walk_one(tmp_path, rows)
    result = counts.as_dict()
    assert json.loads(json.dumps(result)) == result
    assert list(result).index("events_p_by_fee") < list(result).index("events_p_fee_mixed")
