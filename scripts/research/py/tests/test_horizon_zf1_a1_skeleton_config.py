"""Tests of horizon.zf1.skeleton, part 1: the configuration, the day lists, the columns read, the windows of a pass, the
settled bounds and the memory formula. Every file is written by hand and every expected value is written out."""

from __future__ import annotations

import dataclasses
import datetime as dt
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import checks, data, lock, skeleton
from horizon.zf1.data import DataError, DayListError
from tests.test_horizon_zf1_a0_support import DEFAULT_SETS, SPAN_FIRST, write_sets
from tests.test_horizon_zf1_a1_skeleton_support import (
    consecutive,
    day_number,
    make_config,
    micros,
    pr,
    run_walk,
    write_files,
)

D0 = dt.date(2025, 1, 19)  # the Sunday before SPAN_FIRST 2025-01-20
D1 = dt.date(2025, 1, 20)
D2 = dt.date(2025, 1, 21)
D3 = dt.date(2025, 1, 22)
D4 = dt.date(2025, 1, 23)
ROOM_US = 43_195_000_000  # one day, minus two slacks of six hours, minus the 5 s stale limit


def spy_read_day(monkeypatch: pytest.MonkeyPatch) -> list[tuple[dt.date, list[str]]]:
    """Replace `data.read_day` by a wrapper that records (day, columns) and reads the real file."""
    calls: list[tuple[dt.date, list[str]]] = []
    real = data.read_day

    def wrapper(root: Path | str, day: dt.date, columns: Any) -> Iterator[Any]:
        calls.append((day, list(columns)))
        yield from real(root, day, columns)

    monkeypatch.setattr(data, "read_day", wrapper)
    return calls


def one_print_per_day(root: Path, days: list[dt.date]) -> None:
    """One print per day: ids 100, 101, ... in date order, market 1, at 12:00:00 UTC of its day."""
    write_files(root, {d: [pr(d, 100 + i, micros(d, 12))] for i, d in enumerate(days)})


# ---------------------------------------------------------------- the configuration


def test_a_valid_config_is_accepted_at_the_edges(tmp_path: Path) -> None:
    assert lock.CLOCK_SLACK_US == 21_600_000_000 and lock.STALE_US == 5_000_000
    assert 86_400_000_000 - 2 * 21_600_000_000 - 5_000_000 == ROOM_US
    make_config(
        tmp_path,
        d_z_us=ROOM_US,
        d_p_by_fee=(("20", 1),),
        extra_m_offsets_us=(ROOM_US, -ROOM_US),
        extra_t_offsets_us=(-ROOM_US,),
    )
    make_config(tmp_path, event_rule="side")
    make_config(tmp_path, market_scope="other")
    make_config(tmp_path, excluded_months=("2025-02", "2025-03"))
    for index in ([], [5], [3, 9, 12]):
        make_config(tmp_path, account_index=np.array(index, dtype=np.int64))


REFUSALS = [
    ("event_rule", {"event_rule": "bogus"}, "event_rule must be one of order, side"),
    ("d_z zero", {"d_z_us": 0}, "d_z_us must be a positive int"),
    ("d_z negative", {"d_z_us": -300_000}, "d_z_us must be a positive int"),
    ("d_z float", {"d_z_us": 300_000.0}, "d_z_us must be a positive int"),
    ("d_z bool", {"d_z_us": True}, "d_z_us must be a positive int"),
    ("d_p zero", {"d_p_by_fee": (("20", 0),)}, "d_p_by_fee must hold positive int values"),
    ("d_p negative", {"d_p_by_fee": (("20", -1),)}, "d_p_by_fee must hold positive int values"),
    ("d_p none", {"d_p_by_fee": None}, r"d_p_by_fee must be a tuple of \(str, int\) pairs"),
    ("d_p list", {"d_p_by_fee": [("20", 140_000)]}, r"d_p_by_fee must be a tuple of \(str, int\) pairs"),
    ("d_p bool", {"d_p_by_fee": (("20", True),)}, r"d_p_by_fee must be a tuple of \(str, int\) pairs"),
    ("d_p key not a str", {"d_p_by_fee": ((20, 140_000),)}, r"d_p_by_fee must be a tuple of \(str, int\) pairs"),
    ("d_p empty", {"d_p_by_fee": ()}, "d_p_by_fee must not be empty"),
    ("d_p wrong key", {"d_p_by_fee": (("21", 140_000),)}, "d_p_by_fee must hold exactly the taker P keys"),
    (
        "d_p missing a key",
        {"d_p_by_fee": (("20", 140_000), ("21", 1))},
        "d_p_by_fee must hold exactly the taker P keys",
    ),
    ("d_p above int32", {"d_p_by_fee": (("20", 2**31),)}, "d_p_by_fee holds a value above the int32 range"),
    ("m offsets list", {"extra_m_offsets_us": [1]}, "extra_m_offsets_us must be a tuple of ints"),
    ("m offsets float", {"extra_m_offsets_us": (1.5,)}, "extra_m_offsets_us must be a tuple of ints"),
    ("t offsets list", {"extra_t_offsets_us": [1]}, "extra_t_offsets_us must be a tuple of ints"),
    ("t offsets bool", {"extra_t_offsets_us": (True,)}, "extra_t_offsets_us must be a tuple of ints"),
    ("d_z too large", {"d_z_us": ROOM_US + 1}, "d_z_us holds an offset too large"),
    ("d_p too large", {"d_p_by_fee": (("20", ROOM_US + 1),)}, "d_p_by_fee holds an offset too large"),
    ("m offset too large", {"extra_m_offsets_us": (ROOM_US + 1,)}, "extra_m_offsets_us holds an offset too large"),
    ("m offset too negative", {"extra_m_offsets_us": (-ROOM_US - 1,)}, "extra_m_offsets_us holds an offset too large"),
    ("t offset too negative", {"extra_t_offsets_us": (-ROOM_US - 1,)}, "extra_t_offsets_us holds an offset too large"),
    ("months list", {"excluded_months": ["2025-02"]}, "excluded_months must be a tuple"),
    ("account list", {"account_index": [1, 2]}, "account_index must be an int64 numpy array"),
    (
        "account int32",
        {"account_index": np.array([1, 2], dtype=np.int32)},
        "account_index must be an int64 numpy array",
    ),
    ("account 2-d", {"account_index": np.zeros((2, 2), dtype=np.int64)}, "account_index must be one-dimensional"),
    (
        "account unsorted",
        {"account_index": np.array([2, 1], dtype=np.int64)},
        "account_index must be sorted and distinct",
    ),
    (
        "account repeat",
        {"account_index": np.array([1, 1], dtype=np.int64)},
        "account_index must be sorted and distinct",
    ),
    ("scope", {"market_scope": "spot"}, "market_scope must be one of perp, other"),
    (
        "index with other",
        {"account_index": np.array([1], dtype=np.int64), "market_scope": "other"},
        "account_index must be None in the market_scope other",
    ),
]


@pytest.mark.parametrize(
    ("override", "message"), [(o, m) for _, o, m in REFUSALS], ids=[name for name, _, _ in REFUSALS]
)
def test_a_config_refuses_each_bad_field_and_names_it(tmp_path: Path, override: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        make_config(tmp_path, **override)


def test_a_hold_map_of_two_keys_is_accepted_sorted_and_refused_unsorted_repeated_or_with_a_wrong_key(
    tmp_path: Path,
) -> None:
    content = {**DEFAULT_SETS, "taker": {"P": ["20", "21"], "PLUS": ["50"], "ADV": ["7"]}}
    setup = checks.field_setup(write_sets(tmp_path, content), SPAN_FIRST, "us")
    base = make_config(tmp_path)
    good = (("20", 140_000), ("21", 150_000))
    assert dataclasses.replace(base, setup=setup, d_p_by_fee=good).d_p_by_fee == good
    assert skeleton.d_p_pairs({"21": 150_000, "20": 140_000}) == good
    for bad, message in (
        ((("21", 150_000), ("20", 140_000)), "d_p_by_fee must hold distinct keys sorted by key"),
        ((("20", 140_000), ("20", 150_000), ("21", 1)), "d_p_by_fee must hold distinct keys sorted by key"),
        ((("20", 140_000), ("22", 150_000)), "d_p_by_fee must hold exactly the taker P keys"),
        ((("20", 140_000),), "d_p_by_fee must hold exactly the taker P keys"),
    ):
        with pytest.raises(ValueError, match=message):
            dataclasses.replace(base, setup=setup, d_p_by_fee=bad)


def test_an_account_index_of_two_to_the_31_ids_is_refused_before_it_is_sorted_or_copied(tmp_path: Path) -> None:
    # a read-only view of 2**31 equal zeros: it holds no memory, and a sortedness check would say "sorted and distinct"
    index = np.broadcast_to(np.int64(0), (2**31,))
    assert index.dtype == np.int64 and index.ndim == 1 and len(index) == 2**31
    with pytest.raises(ValueError, match="account_index holds 2"):
        make_config(tmp_path, account_index=index)


def test_an_excluded_month_that_is_not_a_month_is_a_data_error(tmp_path: Path) -> None:
    with pytest.raises(DataError, match="not a YYYY-MM month"):
        make_config(tmp_path, excluded_months=("Feb",))
    with pytest.raises(DataError, match="not a YYYY-MM month"):
        make_config(tmp_path, excluded_months=(202502,))


def test_a_config_is_frozen(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    with pytest.raises(dataclasses.FrozenInstanceError):
        config.d_z_us = 1  # type: ignore[misc]


# ---------------------------------------------------------------- the study days and the columns


def test_study_days_run_from_the_day_before_span_first_to_the_hard_last() -> None:
    days = skeleton.study_days(dt.date(2025, 1, 20))
    assert days[0] == dt.date(2025, 1, 19)
    assert days[-1] == dt.date(2026, 6, 30)
    # 2025-01-19 to 2025-12-31 is 347 days (365 - 18) and 2026-01-01 to 2026-06-30 is 181 (31+28+31+30+31+30)
    assert len(days) == 347 + 181 == 528
    assert all(later - earlier == dt.timedelta(days=1) for earlier, later in zip(days, days[1:], strict=False))


def test_study_days_of_a_late_span_first_are_the_ten_days_of_the_end() -> None:
    days = skeleton.study_days(dt.date(2026, 6, 22))
    assert days == [dt.date(2026, 6, day) for day in range(21, 31)]
    assert len(days) == 10


def test_study_days_refuse_a_span_first_that_is_not_a_monday_or_not_in_the_archive() -> None:
    with pytest.raises(DataError, match="not a Monday"):
        skeleton.study_days(dt.date(2025, 1, 21))
    with pytest.raises(DataError, match="before the first archive day"):
        skeleton.study_days(dt.date(2025, 1, 13))


def test_the_columns_read_are_the_return_free_list() -> None:
    assert skeleton.read_columns(checks.Columns()) == [
        "id",
        "market_id",
        "trade_type",
        "is_maker_ask",
        "ask_account_id",
        "bid_account_id",
        "ask_id",
        "bid_id",
        "transaction_time",
        "maker_fee",
        "taker_fee",
    ]


def test_every_file_is_read_with_exactly_those_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = spy_read_day(monkeypatch)
    one_print_per_day(tmp_path / "archive", [D0, D1])
    run_walk(tmp_path / "archive", [D0, D1], make_config(tmp_path))
    assert [day for day, _ in calls] == [D0, D1]
    for _, columns in calls:
        assert columns == skeleton.read_columns(checks.Columns())
        assert not {"price", "size", "usdc_amount"} & set(columns)


# ---------------------------------------------------------------- day lists


@pytest.mark.parametrize(
    ("days", "message"),
    [
        ([], "the day list is empty"),
        ([D1, D0], "not distinct consecutive dates"),
        ([D0, D0], "not distinct consecutive dates"),
        ([D0, D2], "not distinct consecutive dates"),
        ([dt.date(2025, 1, 18), D0], "starts before the day before span_first"),
        ([dt.date(2026, 6, 30), dt.date(2026, 7, 1)], "ends after the last day of the study"),
        (["2025-01-19"], "not a date"),
        # a datetime is a subclass of date, but it carries a time of day and is refused
        ([dt.datetime(2025, 1, 19), dt.datetime(2025, 1, 20)], "not a date"),
        ([D0, dt.datetime(2025, 1, 20)], "not a date"),
    ],
    ids=["empty", "reversed", "repeated", "gap", "too early", "too late", "text", "datetimes", "one datetime"],
)
def test_a_bad_day_list_is_a_day_list_error_with_no_date_and_no_file_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, days: list[Any], message: str
) -> None:
    calls = spy_read_day(monkeypatch)
    with pytest.raises(DayListError, match=message) as caught:
        run_walk(tmp_path / "archive", days, make_config(tmp_path))
    assert not any(ch.isdigit() for ch in str(caught.value))
    assert calls == []


# ---------------------------------------------------------------- windows


def test_a_window_holds_the_files_around_its_centre_and_each_file_is_read_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "archive"
    days = [D0, D1, D2, D3, D4]
    one_print_per_day(root, days)
    calls = spy_read_day(monkeypatch)
    log: list[tuple[dt.date, list[int], int]] = []

    def visit(window: skeleton.Window) -> None:
        log.append((window.centre, sorted(set(window.prints.file_day.tolist())), len(calls)))

    windows, counts = run_walk(root, days, make_config(tmp_path), visit=visit)
    n = [day_number(d) for d in days]
    # (centre, files in the window, files read when the window was visited): a file is read when the window of the day
    # before it first needs it, so the first window holds two files and the last holds two
    assert log == [
        (D0, [n[0], n[1]], 2),
        (D1, [n[0], n[1], n[2]], 3),
        (D2, [n[1], n[2], n[3]], 4),
        (D3, [n[2], n[3], n[4]], 5),
        (D4, [n[3], n[4]], 5),
    ]
    assert [day for day, _ in calls] == days
    assert [w.centre for w in windows] == days
    assert counts.files_read == 5
    assert counts.complete is False
    assert counts.market_scope == "perp"
    for window in windows:
        assert len(window.m_units) == 1
        assert window.prints.file_day[window.m_units.print_index[0]] == day_number(window.centre)


def test_a_window_never_opens_a_day_outside_the_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "archive"
    one_print_per_day(root, [D0, D1, D2, D3])
    calls = spy_read_day(monkeypatch)
    run_walk(root, [D1, D2], make_config(tmp_path))
    assert [day for day, _ in calls] == [D1, D2]


def test_a_missing_file_stops_the_pass_at_the_window_that_needs_it_after_the_earlier_visits(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    one_print_per_day(root, [D0, D1])
    visited: list[dt.date] = []
    with pytest.raises(DataError, match=r"archive day file missing: date=2025-01-21\.trades\.parquet"):
        run_walk(root, [D0, D1, D2], make_config(tmp_path), visit=lambda w: visited.append(w.centre))
    assert visited == [D0]


def test_the_ten_files_of_a_late_span_first_are_a_complete_pass(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    days = consecutive(dt.date(2026, 6, 21), 10)
    one_print_per_day(root, days)
    assert days == skeleton.study_days(dt.date(2026, 6, 22))
    windows, counts = run_walk(root, days, make_config(tmp_path, span_first=dt.date(2026, 6, 22)))
    assert counts.complete is True
    assert counts.files_read == 10
    assert [w.centre for w in windows] == days
    assert [len(w.m_units) for w in windows] == [1] * 10
    assert [len(w.prints) for w in windows] == [2] + [3] * 8 + [2]
    assert counts.prints_kept == {"2026-06": 10}


def test_a_shorter_list_is_not_complete(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    one_print_per_day(root, consecutive(dt.date(2026, 6, 22), 9))
    _, counts = run_walk(
        root, consecutive(dt.date(2026, 6, 22), 9), make_config(tmp_path, span_first=dt.date(2026, 6, 22))
    )
    assert counts.complete is False


# ---------------------------------------------------------------- settled bounds


def test_the_settled_bounds_are_a_day_minus_the_slack_and_the_last_window_holds_the_largest_int64(
    tmp_path: Path,
) -> None:
    root = tmp_path / "archive"
    days = [D0, D1, D2]
    one_print_per_day(root, days)
    windows, _ = run_walk(root, days, make_config(tmp_path))
    slack = 21_600_000_000
    for window, day in zip(windows[:2], days[:2], strict=True):
        assert window.units_settled_us == micros(day + dt.timedelta(days=1)) - slack
        assert window.prints_settled_us == micros(day + dt.timedelta(days=2)) - slack
        assert type(window.units_settled_us) is int
        assert type(window.prints_settled_us) is int
    # written out for the first window: 2025-01-20 00:00:00 UTC is 1,737,331,200 s, minus six hours
    assert windows[0].units_settled_us == 1_737_331_200_000_000 - 21_600_000_000
    assert windows[0].prints_settled_us == 1_737_417_600_000_000 - 21_600_000_000
    assert windows[2].units_settled_us == 2**63 - 1
    assert windows[2].prints_settled_us == 2**63 - 1
    assert type(windows[2].units_settled_us) is int


def test_a_unit_of_a_later_window_is_never_below_the_settled_bound_of_an_earlier_one(tmp_path: Path) -> None:
    # the file of D2 may hold a clock as early as six hours before its day (D1 18:00:00), which is exactly the bound
    # that the window of D1 declares for the units of every later window
    root = tmp_path / "archive"
    early = pr(D2, 7, micros(D2) - 21_600_000_000, timestamp=micros(D2) // 1000)
    late = pr(D1, 8, micros(D2) - 1, timestamp=micros(D1, 23, 59, 59, 999_000) // 1000)
    write_files(root, {D0: [pr(D0, 5, micros(D0, 12))], D1: [late], D2: [early]})
    windows, _ = run_walk(root, [D0, D1, D2], make_config(tmp_path))
    assert windows[0].units_settled_us == micros(D1) - 21_600_000_000
    assert windows[1].units_settled_us == micros(D2) - 21_600_000_000 == micros(D1, 18)
    assert windows[1].m_units.x.tolist() == [micros(D2) - 1]
    assert windows[2].m_units.x.tolist() == [micros(D1, 18)]
    assert windows[1].m_units.x[0] >= windows[0].units_settled_us
    assert windows[2].m_units.x[0] >= windows[1].units_settled_us


def test_both_settled_bounds_hold_between_every_pair_of_windows_of_the_ten_file_pass(tmp_path: Path) -> None:
    slack = 21_600_000_000
    root = tmp_path / "archive"
    days = consecutive(dt.date(2026, 6, 21), 10)
    rows = {}
    for k, day in enumerate(days):
        following = day + dt.timedelta(days=1)
        rows[day] = [
            pr(day, 10 * k + 1, micros(day) - slack),  # the earliest clock a file may hold: six hours before its day
            pr(day, 10 * k + 2, micros(day, 12)),
            pr(day, 10 * k + 3, micros(following, 5)),  # five hours into the next day (a late clock for 2026-06-30)
        ]
    write_files(root, rows)
    windows, _ = run_walk(root, days, make_config(tmp_path, span_first=dt.date(2026, 6, 22)))
    assert len(windows) == 10

    def fresh_x(window: skeleton.Window) -> np.ndarray:
        """The clocks of the prints that the window holds for the first time: those of the file of the next day."""
        return window.prints.x[window.prints.file_day == day_number(window.centre) + 1]

    # the third print of 2026-06-30 is at or after 2026-07-01 and is dropped, so that file holds two prints
    assert [len(fresh_x(w)) for w in windows] == [3] * 8 + [2, 0]
    assert [len(w.m_units) for w in windows] == [3] * 9 + [2]
    for i, earlier in enumerate(windows):
        for later in windows[i + 1 :]:
            assert (later.m_units.x >= earlier.units_settled_us).all()
            assert (later.t_units.x >= earlier.units_settled_us).all()
            assert (fresh_x(later) >= earlier.prints_settled_us).all()
    # the bounds are tight: the earliest print of the next window (and of the file it adds) sits exactly on them
    for i in range(9):
        assert int(windows[i + 1].m_units.x.min()) == windows[i].units_settled_us
    for i in range(8):
        assert int(fresh_x(windows[i + 1]).min()) == windows[i].prints_settled_us


def test_a_print_of_the_file_two_days_on_at_exactly_the_slack_before_its_day_equals_the_prints_settled_bound(
    tmp_path: Path,
) -> None:
    slack = 21_600_000_000
    root = tmp_path / "archive"
    write_files(
        root,
        {D1: [pr(D1, 1, micros(D1, 12))], D2: [pr(D2, 2, micros(D2, 12))], D3: [pr(D3, 3, micros(D3) - slack)]},
    )
    windows, _ = run_walk(root, [D1, D2, D3], make_config(tmp_path))
    x3 = micros(D3) - slack
    assert x3 == micros(D2, 18)  # 2025-01-21 18:00:00 UTC
    assert windows[0].prints_settled_us == x3
    assert 3 not in windows[0].prints.id.tolist()  # the window of D1 holds the files of D1 and D2 only
    # the print is first held by the window of D2 and sits exactly on the bound that the window of D1 declared
    assert windows[1].prints.x[windows[1].prints.id == 3].tolist() == [windows[0].prints_settled_us]


# ---------------------------------------------------------------- the memory formula


def test_the_byte_sizes_are_written_out() -> None:
    assert skeleton.BYTES_PER_PRINT == 68  # lock draft 25 adds the taker fee position (int8)
    assert skeleton.BYTES_PER_M_UNIT == 44
    assert skeleton.BYTES_PER_T_UNIT == 48  # lock draft 25 adds the fee position (int8) and the hold (int32)
    assert skeleton.BYTES_PER_QUERY == 17
    assert skeleton.BYTES_PER_MEMBER == 8
    assert skeleton.BYTES_PER_OFFSET == 8


def array_bytes(window: skeleton.Window) -> int:
    """The sum of the `nbytes` of every array that a window holds (an independent route to `window_bytes`)."""
    total = 0
    for part in (window.prints, window.m_units, window.t_units):
        for item in dataclasses.fields(part):
            value = getattr(part, item.name)
            if item.name == "queries":
                total += sum(q.defined.nbytes + q.a_index.nbytes + q.b_index.nbytes for q in value.values())
            else:
                total += value.nbytes
    return total


def test_window_bytes_equals_the_bytes_of_the_arrays_and_the_formula(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    x = micros(D1, 12)
    # an event of two prints (one taker account, one taker order, one clock) and a single print of another taker
    write_files(
        root,
        {
            D0: [pr(D0, 50, micros(D0, 12))],
            D1: [
                pr(D1, 1, x, taker=2, order=11),
                pr(D1, 2, x, taker=2, order=11),
                pr(D1, 3, x + 10, taker=3, order=12),
            ],
        },
    )
    config = make_config(tmp_path, extra_m_offsets_us=(250_000,), extra_t_offsets_us=(1,))
    windows, _ = run_walk(root, [D0, D1], config)
    window = windows[1]
    assert (len(window.prints), len(window.m_units), len(window.t_units), len(window.t_units.members)) == (4, 3, 2, 3)
    assert len(window.m_units.queries) == 3 and len(window.t_units.queries) == 3
    # 68 x 4 prints, 3 x (44 + 17 x 3) M units, 2 x (56 + 17 x 3) events, 8 for the last offset, 8 x 3 members
    assert 68 * 4 + 3 * (44 + 17 * 3) + 2 * (56 + 17 * 3) + 8 + 8 * 3 == 803
    assert skeleton.window_bytes(window) == 803
    assert array_bytes(window) == 803
