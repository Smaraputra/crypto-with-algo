"""Tests of horizon.zf1.skeleton, part 2: the reference queries (rule 4 item 1). Every expected value is worked out by
hand in the comments: u is the query clock x + offset, a print serves a side only if its clock is at or before u and
above u - 5 s, and ties at one clock go to the larger id."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from horizon.zf1 import skeleton
from tests.test_horizon_zf1_a1_skeleton_support import make_config, micros, pr, run_walk, write_files

D0 = dt.date(2025, 1, 19)
D1 = dt.date(2025, 1, 20)
D2 = dt.date(2025, 1, 21)
B = micros(D1, 12)
S = 1_000_000  # one second in microseconds
Answer = tuple[int | None, int | None, bool]


def served(window: skeleton.Window, units: Any, offset: int) -> dict[int, Answer]:
    """For each unit (by the id of its print): the id of the reference `a`, of `b` (None when absent) and `defined`."""
    query = units.queries[offset]
    ids = window.prints.id
    out: dict[int, Answer] = {}
    for k, p in enumerate(units.print_index.tolist()):
        a, b = int(query.a_index[k]), int(query.b_index[k])
        out[int(ids[p])] = (int(ids[a]) if a >= 0 else None, int(ids[b]) if b >= 0 else None, bool(query.defined[k]))
    return out


def scenario_rows() -> list[dict[str, Any]]:
    """Market 1 (ids 10 to 14), market 2 (ids 20, 21) and four rows that are no print and must never serve."""
    return [
        pr(D1, 10, B, side=1),  # a at b
        pr(D1, 11, B, side=1),  # a at b too: a tie at one clock, the larger id serves
        pr(D1, 12, B + 200_000, side=-1),  # b at b + 0.2 s
        pr(D1, 13, B + 1 * S, side=-1),  # b at b + 1 s
        pr(D1, 14, B + 6 * S, side=1),  # a at b + 6 s
        pr(D1, 20, B + 100_000, side=-1, market=2),
        pr(D1, 21, B + 100_000, side=1, market=2),
        pr(D1, 30, B + 250_000, side=1, maker=5, taker=5),  # equal accounts: dropped, never serves
        pr(D1, 31, B + 1_500_000, side=-1, trade_type="transfer"),  # not a trade: never serves
        pr(D1, 32, B + 500_000, side=1, ask_account_id=None),  # a null account: dropped, never serves
        pr(D1, 33, B + 500_000, side=1, market=3),  # a spot market: not in the scope
    ]


NONE_ANSWER: Answer = (None, None, False)
# u = x + 1 s
AT_PLUS_1S: dict[int, Answer] = {
    10: (11, 13, True),  # a: 10 and 11 tie, 11 serves. b: 13 sits exactly at u = b + 1 s and is used
    11: (11, 13, True),  # the print is its own `a` (its clock is at or before u)
    12: (11, 13, True),  # u = b + 1.2 s. The dropped 30 (b + 0.25 s) and 32 (b + 0.5 s) are not `a`
    13: (11, 13, True),  # u = b + 2 s. The non-trade 31 (b + 1.5 s) is not `b`. The print is its own `b`
    14: (14, None, False),  # u = b + 7 s: `a` is the print itself, 13 (b + 1 s) is not above u - 5 s = b + 2 s
    20: (21, 20, True),  # market 2 only: the market 1 prints never serve it
    21: (21, 20, True),
}
# u = x + 2 s
AT_PLUS_2S: dict[int, Answer] = dict(AT_PLUS_1S)
# u = x - 0.3 s
AT_MINUS_300MS: dict[int, Answer] = {
    10: NONE_ANSWER,  # u = b - 0.3 s: nothing at or before
    11: NONE_ANSWER,
    12: NONE_ANSWER,  # u = b - 0.1 s
    13: (11, 12, True),  # u = b + 0.7 s: a 11 (not 30, 32), b 12 (13 is later than u)
    14: (None, 13, False),  # u = b + 5.7 s: 11 sits at b, not above u - 5 s = b + 0.7 s, so `a` is stale. b is 13
    20: NONE_ANSWER,
    21: NONE_ANSWER,
}
# u = x - 0.14 s
AT_MINUS_140MS: dict[int, Answer] = {
    10: NONE_ANSWER,
    11: NONE_ANSWER,
    12: (11, None, False),  # u = b + 0.06 s: a 11, no `b` yet (12 itself is at b + 0.2 s)
    13: (11, 12, True),  # u = b + 0.86 s
    14: (None, 13, False),  # u = b + 5.86 s: `a` at b is stale (needs above b + 0.86 s), b is 13
    20: NONE_ANSWER,
    21: NONE_ANSWER,
}


def test_m_references_by_hand_with_ties_exact_clocks_stale_prints_and_rows_that_never_serve(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", {D1: scenario_rows()})
    config = make_config(tmp_path, extra_m_offsets_us=(2 * S,))
    [window], _ = run_walk(tmp_path / "archive", [D1], config)
    assert window.prints.id.tolist() == [10, 11, 12, 13, 14, 20, 21]
    assert window.prints.market.tolist() == [1, 1, 1, 1, 1, 2, 2]
    assert sorted(window.m_units.queries) == [-300_000, 1 * S, 2 * S]
    assert served(window, window.m_units, 1 * S) == AT_PLUS_1S
    assert served(window, window.m_units, 2 * S) == AT_PLUS_2S
    assert served(window, window.m_units, -300_000) == AT_MINUS_300MS


def test_t_references_by_hand_at_both_hold_offsets(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", {D1: scenario_rows()})
    [window], _ = run_walk(tmp_path / "archive", [D1], make_config(tmp_path))
    # every print here is its own taker event (the taker order ids differ), so the units are the prints
    assert window.t_units.print_index.tolist() == window.m_units.print_index.tolist()
    assert sorted(window.t_units.queries) == [-300_000, -140_000]
    assert served(window, window.t_units, -300_000) == AT_MINUS_300MS
    assert served(window, window.t_units, -140_000) == AT_MINUS_140MS


@pytest.mark.parametrize(
    ("unit_x_after_b", "expected_a"),
    [(5_300_000, None), (5_299_999, 1)],
    ids=["exactly 5 s old is stale", "one microsecond younger is fresh"],
)
def test_a_print_exactly_five_seconds_before_the_query_clock_is_stale(
    tmp_path: Path, unit_x_after_b: int, expected_a: int | None
) -> None:
    # u = x - 0.3 s. For x = b + 5.3 s, u = b + 5 s and the print at b is exactly u - 5 s: not above it, so stale.
    write_files(tmp_path / "archive", {D1: [pr(D1, 1, B, side=1), pr(D1, 3, B + unit_x_after_b, side=-1)]})
    [window], _ = run_walk(tmp_path / "archive", [D1], make_config(tmp_path))
    answer = served(window, window.m_units, -300_000)[3]
    assert answer == (expected_a, None, False)


def test_a_print_at_exactly_the_query_clock_is_used(tmp_path: Path) -> None:
    # unit 2 (side -1) at b + 1 s with offset -300 ms looks at u = b + 0.7 s: the print 1 (side +1) at exactly b + 0.7 s
    write_files(tmp_path / "archive", {D1: [pr(D1, 1, B + 700_000, side=1), pr(D1, 2, B + 1 * S, side=-1)]})
    [window], _ = run_walk(tmp_path / "archive", [D1], make_config(tmp_path))
    assert served(window, window.m_units, -300_000)[2] == (1, None, False)
    # one microsecond before u it is not yet there
    write_files(tmp_path / "other", {D1: [pr(D1, 1, B + 700_001, side=1), pr(D1, 2, B + 1 * S, side=-1)]})
    [window], _ = run_walk(tmp_path / "other", [D1], make_config(tmp_path))
    assert served(window, window.m_units, -300_000)[2] == (None, None, False)


def test_an_offset_given_twice_or_that_equals_a_judged_offset_is_queried_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_files(tmp_path / "archive", {D1: scenario_rows()})
    asked: list[int] = []
    real = skeleton._query_offset

    def spy(lookup: Any, segments: Any, unit_x: Any, offset: int) -> skeleton.Query:
        asked.append(offset)
        return real(lookup, segments, unit_x, offset)

    monkeypatch.setattr(skeleton, "_query_offset", spy)
    config = make_config(tmp_path, extra_m_offsets_us=(1 * S, 7, -300_000), extra_t_offsets_us=(-140_000, 9, -300_000))
    [window], _ = run_walk(tmp_path / "archive", [D1], config)
    # leg M: {+1 s, -300 ms} and the extras {7} once each, in order; leg T: {-300 ms, -140 ms} and {9}
    assert asked == [-300_000, 7, 1 * S, -300_000, -140_000, 9]
    assert set(window.m_units.queries) == {-300_000, 7, 1 * S}
    assert set(window.t_units.queries) == {-300_000, -140_000, 9}


# ---------------------------------------------------------------- across files and midnight


def test_the_window_orders_prints_by_market_clock_and_id_across_files(tmp_path: Path) -> None:
    write_files(
        tmp_path / "archive",
        {
            D0: [
                pr(D0, 1, micros(D1) - 500_000, side=1),
                pr(D0, 2, micros(D1) - 400_000, side=-1),
                pr(D0, 6, micros(D1) + 100_000, side=1),  # the same clock as id 3 of the next file
            ],
            D1: [pr(D1, 3, micros(D1) + 100_000, side=1)],
            D2: [pr(D2, 4, micros(D1, 20), side=-1), pr(D2, 5, micros(D1, 20), side=1)],  # D2 file, clock in D1
        },
    )
    windows, _ = run_walk(tmp_path / "archive", [D0, D1, D2], make_config(tmp_path))
    n = [(d - dt.date(1970, 1, 1)).days for d in (D0, D1, D2)]
    window = windows[1]
    assert window.prints.id.tolist() == [1, 2, 3, 6, 4, 5]
    assert window.prints.file_day.tolist() == [n[0], n[0], n[1], n[0], n[2], n[2]]
    assert window.m_units.print_index.tolist() == [2]
    # the unit 3 looks back over midnight (ids 1 and 2 are in the file of D0) and at +1 s takes the larger id 6
    assert served(window, window.m_units, -300_000) == {3: (1, 2, True)}
    assert served(window, window.m_units, 1 * S) == {3: (6, 2, True)}
    assert served(window, window.t_units, -300_000) == {3: (1, 2, True)}
    assert [w.prints.id.tolist() for w in windows] == [[1, 2, 3, 6], [1, 2, 3, 6, 4, 5], [3, 4, 5]]
    assert [windows[0].prints.id[i] for i in windows[0].m_units.print_index] == [1, 2, 6]
    assert [windows[2].prints.id[i] for i in windows[2].m_units.print_index] == [4, 5]


def test_a_reference_is_found_in_the_next_file_and_a_print_at_exactly_the_clock_across_midnight_is_used(
    tmp_path: Path,
) -> None:
    write_files(
        tmp_path / "archive",
        {
            D1: [pr(D1, 7, micros(D1, 23, 59, 59, 900_000), side=-1)],
            D2: [pr(D2, 8, micros(D2) + 200_000, side=1), pr(D2, 9, micros(D2) + 300_000, side=-1)],
        },
    )
    windows, _ = run_walk(tmp_path / "archive", [D1, D2], make_config(tmp_path))
    # window of D1: the unit 7 at +1 s asks at D2 + 0.9 s: a is 8 and b is 9, both in the file of D2
    assert served(windows[0], windows[0].m_units, 1 * S) == {7: (8, 9, True)}
    # window of D2: the unit 8 at -300 ms asks at D2 - 0.1 s: no a, and b is 7, whose clock is exactly that
    assert micros(D1, 23, 59, 59, 900_000) == micros(D2) - 100_000
    assert served(windows[1], windows[1].m_units, -300_000) == {8: (None, 7, False), 9: (None, 7, False)}
