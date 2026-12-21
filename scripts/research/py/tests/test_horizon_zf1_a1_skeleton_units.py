"""Tests of horizon.zf1.skeleton, part 3: the units of both legs (rule 6 and 7), the taker events, the minute and the
week of a unit and the JUDGED flag. Every expected value is written out."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np

from horizon.zf1 import skeleton
from tests.test_horizon_zf1_a1_skeleton_support import (
    consecutive,
    make_config,
    micros,
    pr,
    run_walk,
    write_files,
)

D0 = dt.date(2025, 1, 19)
D1 = dt.date(2025, 1, 20)
D2 = dt.date(2025, 1, 21)
B = micros(D1, 12)
S = 1_000_000


def event_rows() -> list[dict[str, object]]:
    """Market 1 and market 2 prints that form taker events. The taker is account 2 unless stated."""
    return [
        pr(D1, 1, B, order=50),
        pr(D1, 2, B, order=50),
        pr(D1, 3, B, order=50),  # ids 1, 2, 3: one event (one taker, one order, one clock)
        pr(D1, 13, B, taker=3, order=50),  # another taker: its own event
        pr(D1, 12, B, market=2, order=50),  # another market: its own event
        pr(D1, 4, B + S, order=60),
        pr(D1, 5, B + S, order=61),  # two orders at one clock: two events under "order", one under "side"
        pr(D1, 6, B + 2 * S, side=1, order=70),
        pr(D1, 7, B + 2 * S, side=-1, order=70),  # one order, two sides: one event under "order", mixed in side
        pr(D1, 8, B + 3 * S, order=71),
        pr(D1, 9, B + 3 * S, order=71, taker_fee=20),  # one order, two taker classes (Z and P): mixed in class
        pr(D1, 10, B + 4 * S, side=1, order=72),
        pr(D1, 11, B + 4 * S, side=-1, order=72, taker_fee=20),  # two sides and two classes: mixed in both
    ]


def ids_at(window: skeleton.Window, indices: object) -> list[int]:
    return [int(window.prints.id[i]) for i in np.asarray(indices).tolist()]


def test_the_taker_events_of_the_order_rule_and_their_members(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", {D1: event_rows()})
    [window], counts = run_walk(tmp_path / "archive", [D1], make_config(tmp_path, event_rule="order"))
    t = window.t_units
    assert window.prints.id.tolist() == [1, 2, 3, 13, 4, 5, 6, 7, 8, 9, 10, 11, 12]
    # events in the window order of their smallest-id print (ids 1, 13, 4, 5, 6, 8, 10 of market 1, then 12 of market 2)
    assert ids_at(window, t.print_index) == [1, 13, 4, 5, 6, 8, 10, 12]
    assert t.market.tolist() == [1, 1, 1, 1, 1, 1, 1, 2]
    assert t.x.tolist() == [B, B, B + S, B + S, B + 2 * S, B + 3 * S, B + 4 * S, B]
    assert ids_at(window, t.members) == [1, 2, 3, 13, 4, 5, 6, 7, 8, 9, 10, 11, 12]
    assert t.member_offsets.tolist() == [0, 3, 4, 5, 6, 8, 10, 12, 13]
    # the class of the event is that of its smallest-id print: 8 and 10 hold the Z class (0), their partners hold P (1)
    assert t.cls.tolist() == [0] * 8
    assert counts.as_dict()["events_mixed"] == {"2025-01": {"both": 1, "class": 1, "side": 1}}


def test_the_taker_events_of_the_side_rule_group_by_side_instead_of_order(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", {D1: event_rows()})
    [window], counts = run_walk(tmp_path / "archive", [D1], make_config(tmp_path, event_rule="side"))
    t = window.t_units
    # ids 4 and 5 (one side, one clock, two orders) are now one event, ids 6 and 7 are two, ids 10 and 11 are two
    assert ids_at(window, t.print_index) == [1, 13, 4, 6, 7, 8, 10, 11, 12]
    assert ids_at(window, t.members) == [1, 2, 3, 13, 4, 5, 6, 7, 8, 9, 10, 11, 12]
    assert t.member_offsets.tolist() == [0, 3, 4, 6, 7, 8, 10, 11, 12, 13]
    assert t.side.tolist() == [1, 1, 1, 1, -1, 1, 1, -1, 1]
    # only ids 8 and 9 still form a mixed event (their classes differ and their side does not)
    assert counts.as_dict()["events_mixed"] == {"2025-01": {"both": 0, "class": 1, "side": 0}}


def test_an_event_that_lies_in_two_files_is_built_once_in_the_window_of_its_smallest_id_print(tmp_path: Path) -> None:
    x_a = micros(D2) - 1  # the last microsecond of D1
    x_b = micros(D2) - 2
    write_files(
        tmp_path / "archive",
        {
            # event A: ids 20 (file D1) and 21 (file D2), the smallest id is in D1, and its classes differ
            # event B: ids 40 (file D2) and 41 (file D1), the smallest id is in D2
            D1: [pr(D1, 20, x_a, order=90), pr(D1, 41, x_b, order=91)],
            D2: [pr(D2, 21, x_a, order=90, taker_fee=20), pr(D2, 40, x_b, order=91)],
        },
    )
    [w1, w2], counts = run_walk(tmp_path / "archive", [D1, D2], make_config(tmp_path))
    assert w1.prints.id.tolist() == w2.prints.id.tolist() == [40, 41, 20, 21]
    assert ids_at(w1, w1.m_units.print_index) == [41, 20]
    assert ids_at(w2, w2.m_units.print_index) == [40, 21]
    assert ids_at(w1, w1.t_units.print_index) == [20]
    assert ids_at(w1, w1.t_units.members) == [20, 21]
    assert w1.t_units.member_offsets.tolist() == [0, 2]
    assert ids_at(w2, w2.t_units.print_index) == [40]
    assert ids_at(w2, w2.t_units.members) == [40, 41]
    assert w2.t_units.member_offsets.tolist() == [0, 2]
    # the mixed event is counted once, in the window that owns it
    assert counts.as_dict()["events_mixed"] == {"2025-01": {"both": 0, "class": 1, "side": 0}}


def test_the_arrays_have_the_declared_dtypes_and_the_same_length(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", {D1: event_rows()})
    [window], _ = run_walk(tmp_path / "archive", [D1], make_config(tmp_path))
    for name, dtype in skeleton.PRINT_DTYPES.items():
        assert getattr(window.prints, name).dtype == dtype, name
        assert len(getattr(window.prints, name)) == 13
    for name, dtype in skeleton.UNIT_DTYPES.items():
        assert getattr(window.m_units, name).dtype == dtype, name
        assert len(getattr(window.m_units, name)) == 13
        if name != "counter_cls":
            assert getattr(window.t_units, name).dtype == dtype, name
            assert len(getattr(window.t_units, name)) == 8
    assert window.t_units.members.dtype == np.int64 and window.t_units.member_offsets.dtype == np.int64
    for units in (window.m_units, window.t_units):
        for query in units.queries.values():
            assert query.defined.dtype == np.bool_
            assert query.a_index.dtype == np.int64 and query.b_index.dtype == np.int64
            assert len(query.defined) == len(query.a_index) == len(query.b_index) == len(units)
    # written out: market int32, id and x int64, side int8, the codes int32
    assert str(window.prints.market.dtype) == "int32"
    assert str(window.prints.x.dtype) == "int64"
    assert str(window.prints.side.dtype) == "int8"
    assert str(window.prints.maker_code.dtype) == "int32"
    assert str(window.m_units.minute.dtype) == "int64"
    assert str(window.m_units.week.dtype) == "int32"


def test_a_window_with_no_print_has_empty_units_and_one_offset(tmp_path: Path) -> None:
    # the only print has equal accounts, so it is dropped and the window holds nothing
    write_files(tmp_path / "archive", {D1: [pr(D1, 1, B, maker=4, taker=4)]})
    [window], counts = run_walk(tmp_path / "archive", [D1], make_config(tmp_path))
    assert len(window.prints) == 0 and len(window.m_units) == 0 and len(window.t_units) == 0
    assert window.t_units.members.tolist() == []
    assert window.t_units.member_offsets.tolist() == [0]
    assert sorted(window.m_units.queries) == [-300_000, 1_000_000]
    assert all(len(q.defined) == 0 for q in window.m_units.queries.values())
    assert counts.as_dict()["events_mixed"] == {}
    assert skeleton.window_bytes(window) == 8  # the one offset entry


# ---------------------------------------------------------------- minute and week


def test_the_minute_and_the_week_at_the_end_of_sunday_and_the_start_of_monday(tmp_path: Path) -> None:
    sunday, monday = dt.date(2025, 1, 26), dt.date(2025, 1, 27)
    last_us = micros(sunday, 23, 59, 59, 999_999)
    assert last_us == 1_737_936_000_000_000 - 1  # Monday 2025-01-27 00:00:00 UTC is 1,737,936,000 s
    write_files(
        tmp_path / "archive",
        {sunday: [pr(sunday, 1, last_us)], monday: [pr(monday, 2, micros(monday))]},
    )
    windows, _ = run_walk(tmp_path / "archive", [sunday, monday], make_config(tmp_path))
    first, second = windows[0], windows[1]
    # 1,737,936,000 s is minute 28,965,600 exactly (1,737,936,000 / 60), so Sunday's last microsecond is one minute less
    assert first.m_units.minute.tolist() == [28_965_599]
    assert second.m_units.minute.tolist() == [28_965_600]
    assert first.t_units.minute.tolist() == [28_965_599]
    assert second.t_units.minute.tolist() == [28_965_600]
    # the Monday of 2025-01-20 is day 20,108 (1,737,331,200 s / 86,400), the next Monday is day 20,115
    assert first.m_units.week.tolist() == [20_108]
    assert second.m_units.week.tolist() == [20_115]
    assert first.t_units.week.tolist() == [20_108]
    assert second.t_units.week.tolist() == [20_115]
    assert first.m_units.judged.tolist() == [True] and second.m_units.judged.tolist() == [True]


# ---------------------------------------------------------------- JUDGED


def units_by_id(windows: list[skeleton.Window], field: str) -> dict[int, object]:
    """The value of `field` for every M unit, by the id of its print, over all windows."""
    out: dict[int, object] = {}
    for window in windows:
        values = getattr(window.m_units, field).tolist()
        for p, value in zip(window.m_units.print_index.tolist(), values, strict=True):
            out[int(window.prints.id[p])] = value
    return out


def test_judged_follows_span_first_the_excluded_months_and_the_whole_week(tmp_path: Path) -> None:
    days = consecutive(D0, 16)  # 2025-01-19 to 2025-02-03
    rows = {d: [pr(d, 100 + k, micros(d, 12))] for k, d in enumerate(days)}
    # a print of the file of Sunday 2025-01-26 whose clock is already in the week after (Monday 02:00)
    rows[dt.date(2025, 1, 26)].append(pr(dt.date(2025, 1, 26), 900, micros(dt.date(2025, 1, 27), 2)))
    write_files(tmp_path / "archive", rows)
    config = make_config(tmp_path, excluded_months=("2025-02",))
    windows, _ = run_walk(tmp_path / "archive", days, config)
    judged = units_by_id(windows, "judged")
    expected = {
        100: False,  # 2025-01-19: the file is before SPAN_FIRST (a reference-only file)
        **{i: True for i in range(101, 108)},  # 2025-01-20 to 2025-01-26: the first full week, no excluded month
        900: False,  # a clock in the week of 2025-01-27, which holds days of the excluded month
        **{i: False for i in range(108, 113)},  # 2025-01-27 to 2025-01-31: January, but their week holds 2025-02-01
        **{i: False for i in (113, 114, 115)},  # 2025-02-01, 02, 03: the excluded month itself
    }
    assert judged == expected
    # the T units (one event per print here) carry the same flags
    t_judged = {}
    for window in windows:
        for p, value in zip(window.t_units.print_index.tolist(), window.t_units.judged.tolist(), strict=True):
            t_judged[int(window.prints.id[p])] = value
    assert t_judged == expected
    weeks = units_by_id(windows, "week")
    assert weeks == {
        100: 20_101,  # the Monday 2025-01-13
        **{i: 20_108 for i in range(101, 108)},
        900: 20_115,
        **{i: 20_115 for i in range(108, 115)},
        115: 20_122,
    }


def test_the_last_judged_week_ends_on_the_last_sunday_before_the_hard_last_day(tmp_path: Path) -> None:
    days = consecutive(dt.date(2026, 6, 21), 10)  # Sunday 2026-06-21 to Tuesday 2026-06-30
    rows = {d: [pr(d, 100 + k, micros(d, 12))] for k, d in enumerate(days)}
    rows[dt.date(2026, 6, 28)].append(pr(dt.date(2026, 6, 28), 900, micros(dt.date(2026, 6, 29), 1)))
    write_files(tmp_path / "archive", rows)
    config = make_config(tmp_path, span_first=dt.date(2026, 6, 22))
    windows, _ = run_walk(tmp_path / "archive", days, config)
    assert units_by_id(windows, "judged") == {
        100: False,  # 2026-06-21, before SPAN_FIRST
        **{i: True for i in range(101, 108)},  # 2026-06-22 to 2026-06-28, the last full week
        900: False,  # a clock on Monday 2026-06-29, in a week that ends after the last day
        108: False,  # 2026-06-29
        109: False,  # 2026-06-30
    }


def test_the_file_clause_of_judged_makes_a_unit_false_although_the_week_of_its_clock_is_judged(tmp_path: Path) -> None:
    """Each unit below has a clock in a week that the week clause alone would call judged, so only the file clause of
    `_judged` (the file is before SPAN_FIRST, after the last judged Sunday, or in an excluded month) makes it False.
    A control print in a judged file of the same week is True."""
    # (a) the file of Sunday 2025-01-19 is before SPAN_FIRST (2025-01-20), the clock 2025-01-20 00:30 is in the judged
    # week Monday 2025-01-20 to Sunday 2025-01-26 (day 20,108): without the file clause this unit would be True
    jan19, jan20 = dt.date(2025, 1, 19), dt.date(2025, 1, 20)
    write_files(
        tmp_path / "a",
        {jan19: [pr(jan19, 1, micros(jan20, 0, 30))], jan20: [pr(jan20, 3, micros(jan20, 12))]},
    )
    windows, _ = run_walk(tmp_path / "a", [jan19, jan20], make_config(tmp_path))
    assert units_by_id(windows, "week") == {1: 20_108, 3: 20_108}
    assert units_by_id(windows, "judged") == {1: False, 3: True}
    # (b) the file of Monday 2026-06-29 is after the last judged Sunday (2026-06-28), the clock 2026-06-28 23:00 is in
    # the judged week Monday 2026-06-22 (day 20,626) to Sunday 2026-06-28: without the file clause this unit would be
    # True
    jun28, jun29 = dt.date(2026, 6, 28), dt.date(2026, 6, 29)
    write_files(
        tmp_path / "b",
        {jun28: [pr(jun28, 2, micros(jun28, 12))], jun29: [pr(jun29, 1, micros(jun28, 23))]},
    )
    config = make_config(tmp_path, span_first=dt.date(2026, 6, 22))
    windows, _ = run_walk(tmp_path / "b", [jun28, jun29], config)
    assert units_by_id(windows, "week") == {1: 20_626, 2: 20_626}
    assert units_by_id(windows, "judged") == {1: False, 2: True}
    # (c) the file of Monday 2025-09-01 is in the excluded month 2025-09, the clock 2025-08-31 22:00 is in the week
    # Monday 2025-08-25 (day 20,325) to Sunday 2025-08-31, which holds no day of September: without the file clause this
    # unit would be True. With no excluded month the same row is True.
    aug31, sep1 = dt.date(2025, 8, 31), dt.date(2025, 9, 1)
    rows = {aug31: [pr(aug31, 2, micros(aug31, 12))], sep1: [pr(sep1, 1, micros(aug31, 22))]}
    write_files(tmp_path / "c", rows)
    excluded = run_walk(tmp_path / "c", [aug31, sep1], make_config(tmp_path, excluded_months=("2025-09",)))[0]
    assert units_by_id(excluded, "week") == {1: 20_325, 2: 20_325}
    assert units_by_id(excluded, "judged") == {1: False, 2: True}
    included = run_walk(tmp_path / "c", [aug31, sep1], make_config(tmp_path))[0]
    assert units_by_id(included, "judged") == {1: True, 2: True}
