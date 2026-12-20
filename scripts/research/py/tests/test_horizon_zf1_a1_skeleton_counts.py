"""Tests of horizon.zf1.skeleton, part 4: the counts of a pass, the clock rules, the scopes, the stops, the account
codes and the rule that no message and no count holds an account id."""

from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa
import pytest

from horizon.zf1 import skeleton
from horizon.zf1.data import DataError, ReaderError
from tests.test_horizon_zf1_a1_skeleton_support import (
    ACCOUNT,
    TYPES,
    WIDE_SCHEMA,
    assert_no_account_id,
    make_config,
    micros,
    pr,
    run_walk,
    write_files,
)
from tests.test_horizon_zf1_data import write_day

D0 = dt.date(2025, 1, 19)
D1 = dt.date(2025, 1, 20)
D2 = dt.date(2025, 1, 21)
B = micros(D1, 12)
S = 1_000_000


def total(nested: Mapping[str, Mapping[str, int]]) -> int:
    return sum(sum(inner.values()) for inner in nested.values())


def assert_count_identity(counts: skeleton.SkeletonCounts) -> None:
    """Every row the print filter kept is a missing clock, a clock after the last day, or a kept print."""
    assert counts.print_filter.rows_kept == (
        total(counts.clock_missing_by_market) + total(counts.x_after_hard_last) + sum(counts.prints_kept.values())
    )


def assert_json_ready(value: Any) -> None:
    """Keys are strings, leaves are str, bool or Python int (never a numpy integer)."""
    if isinstance(value, dict):
        for key, inner in value.items():
            assert type(key) is str, key
            assert_json_ready(inner)
    else:
        assert type(value) in (str, bool, int), (type(value), value)


def stop(tmp_path: Path, per_day: dict[dt.date, list[dict[str, Any]]], match: str, **config: Any) -> str:
    """Write the files, expect a DataError whose text matches, check it holds no account id, return the text."""
    days = sorted(per_day)
    write_files(tmp_path / "archive", per_day)
    with pytest.raises(DataError, match=match) as caught:
        run_walk(tmp_path / "archive", days, make_config(tmp_path, **config))
    text = str(caught.value)
    assert_no_account_id(text)
    return text


# ---------------------------------------------------------------- the event clock


def test_a_pass_in_microseconds_and_a_pass_in_milliseconds_give_the_same_arrays(tmp_path: Path) -> None:
    us_rows = [pr(D1, 1, B), pr(D1, 2, B + S, side=-1)]
    ms_rows = [pr(D1, 1, B, transaction_time=B // 1000), pr(D1, 2, B + S, side=-1, transaction_time=(B + S) // 1000)]
    write_files(tmp_path / "us", {D1: us_rows})
    write_files(tmp_path / "ms", {D1: ms_rows})
    [from_us], _ = run_walk(tmp_path / "us", [D1], make_config(tmp_path, unit="us"))
    [from_ms], _ = run_walk(tmp_path / "ms", [D1], make_config(tmp_path, unit="ms"))
    assert from_us.prints.x.tolist() == [B, B + S]
    for name in skeleton.PRINT_DTYPES:
        assert np.array_equal(getattr(from_us.prints, name), getattr(from_ms.prints, name)), name
    assert from_us.m_units.minute.tolist() == from_ms.m_units.minute.tolist()


def test_a_wrong_unit_stops_in_both_directions(tmp_path: Path) -> None:
    ms_rows = [pr(D1, 1, B, transaction_time=B // 1000)]
    write_files(tmp_path / "ms", {D1: ms_rows})
    with pytest.raises(DataError, match="1 row.s. with an event clock more than one day from the block time"):
        run_walk(tmp_path / "ms", [D1], make_config(tmp_path, unit="us"))
    write_files(tmp_path / "us", {D1: [pr(D1, 1, B)]})
    with pytest.raises(DataError, match="1 row.s. with an event clock more than one day from the block time"):
        run_walk(tmp_path / "us", [D1], make_config(tmp_path, unit="ms"))


@pytest.mark.parametrize(
    ("block_hour", "delta_us", "stops"),
    [
        (1, 21_600_000_000, False),  # exactly six hours after the block time
        (1, 21_600_001_000, True),  # one millisecond more
        (12, -21_600_000_000, False),  # exactly six hours before
        (12, -21_600_001_000, True),
    ],
    ids=["+6h", "+6h and 1 ms", "-6h", "-6h and 1 ms"],
)
def test_the_window_guard_stops_a_print_more_than_six_hours_from_its_block_time(
    tmp_path: Path, block_hour: int, delta_us: int, stops: bool
) -> None:
    block = micros(D1, block_hour) // 1000
    rows = [pr(D1, 1, block * 1000 + delta_us, timestamp=block)]
    if stops:
        stop(
            tmp_path,
            {D1: rows},
            r"window guard, 1 print\(s\) with an event clock more than six hours from the block time",
        )
        return
    write_files(tmp_path / "archive", {D1: rows})
    [window], counts = run_walk(tmp_path / "archive", [D1], make_config(tmp_path))
    assert window.prints.x.tolist() == [block * 1000 + delta_us]
    assert counts.prints_kept == {"2025-01": 1}


def test_the_window_guard_judges_only_the_prints_that_remain(tmp_path: Path) -> None:
    block = micros(D1, 1) // 1000
    far = block * 1000 + 36_000_000_000  # ten hours after the block time
    rows = [
        pr(D1, 1, B),
        pr(D1, 2, far, timestamp=block, maker=3, taker=3),  # equal accounts: dropped before the guard
        pr(D1, 3, None),  # a null clock: counted as missing, never judged
    ]
    write_files(tmp_path / "archive", {D1: rows})
    [window], counts = run_walk(tmp_path / "archive", [D1], make_config(tmp_path))
    assert window.prints.id.tolist() == [1]
    assert counts.prints_kept == {"2025-01": 1}
    assert counts.clock_missing_by_market == {"2025-01": {"1": 1}}
    assert counts.rows_equal_accounts_by_month == {"2025-01": 1}
    assert_count_identity(counts)


def test_a_null_or_zero_clock_is_counted_by_month_market_and_both_classes(tmp_path: Path) -> None:
    write_files(
        tmp_path / "archive",
        {
            D0: [pr(D0, 4, None, maker_fee=None, taker_fee=None), pr(D0, 6, micros(D0, 12))],
            D1: [
                pr(D1, 1, None, maker_fee=None, taker_fee=20),
                pr(D1, 2, 0, maker_fee=50, taker_fee=None),
                pr(D1, 3, B),
            ],
        },
    )
    [_, window], counts = run_walk(tmp_path / "archive", [D0, D1], make_config(tmp_path))
    assert window.prints.id.tolist() == [6, 3]
    assert counts.clock_missing_by_market == {"2025-01": {"1": 3}}
    # a null fee is NULL_BEFORE_SPAN in the file of 2025-01-19 (before SPAN_FIRST) and Z on or after 2025-01-20
    assert counts.clock_missing_by_maker_class == {"2025-01": {"NULL_BEFORE_SPAN": 1, "PLUS": 1, "Z": 1}}
    assert counts.clock_missing_by_taker_class == {"2025-01": {"NULL_BEFORE_SPAN": 1, "P": 1, "Z": 1}}
    assert counts.prints_kept == {"2025-01": 2}
    assert counts.print_filter.rows_kept == 5
    assert_count_identity(counts)


def test_a_clock_at_or_after_the_first_of_july_2026_is_dropped_and_counted(tmp_path: Path) -> None:
    nothing_from = micros(dt.date(2026, 7, 1))
    assert nothing_from == 1_782_864_000_000_000  # 2026-07-01 00:00:00 UTC in microseconds
    j29, j30 = dt.date(2026, 6, 29), dt.date(2026, 6, 30)
    write_files(
        tmp_path / "archive",
        {
            j29: [pr(j29, 10, micros(j29, 12))],
            j30: [
                pr(j30, 1, nothing_from - 1),  # the last microsecond before: kept
                pr(j30, 2, nothing_from),  # exactly the boundary: dropped
                pr(j30, 3, nothing_from + 3_600_000_000, market=2),  # one hour later, another market: dropped
            ],
        },
    )
    config = make_config(tmp_path, span_first=dt.date(2026, 6, 22))
    [_, window], counts = run_walk(tmp_path / "archive", [j29, j30], config)
    assert window.prints.id.tolist() == [10, 1]
    assert counts.x_after_hard_last == {"2026-06": {"1": 1, "2": 1}}
    assert counts.prints_kept == {"2026-06": 2}
    assert counts.print_filter.rows_kept == 4
    assert_count_identity(counts)


# ---------------------------------------------------------------- the scopes and the counts by market and type


def scope_rows() -> list[dict[str, Any]]:
    """13 rows of one day. Perp markets 1 and 2, spot market 3, market 7 that the markets file does not list."""
    return [
        pr(D1, 1, B + 1 * S, market=1),
        pr(D1, 2, B + 2 * S, market=1, trade_type="transfer"),
        pr(D1, 3, B + 3 * S, market=1, trade_type=None),
        pr(D1, 4, B + 4 * S, market=1, trade_type="(null)"),
        pr(D1, 5, B + 5 * S, market=1, trade_type="(other)"),
        pr(D1, 6, B + 6 * S, market=2),
        pr(D1, 7, B + 7 * S, market=3),
        pr(D1, 8, B + 8 * S, market=3, trade_type="transfer"),
        pr(D1, 9, B + 9 * S, market=7),
        pr(D1, 10, B + 10 * S, market=None),
        pr(D1, 11, B + 11 * S, market=None, trade_type="transfer"),
        pr(D1, 12, B + 12 * S, market=1, maker=5, taker=5),
        pr(D1, 13, B + 13 * S, market=3, maker=5, taker=5),
    ]


# step 1 counts the whole row group in both scopes: market 1 holds ids 1 to 5 and 12, market 3 ids 7, 8 and 13
ROWS_BY_MARKET = {"1": 6, "2": 1, "3": 3, "7": 1, "null": 2}
TRADE_ROWS_BY_MARKET = {"1": 2, "2": 1, "3": 2, "7": 1, "null": 1}


def test_the_perp_scope_counts_its_rows_by_market_type_and_reason(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", {D1: scope_rows()})
    [window], counts = run_walk(tmp_path / "archive", [D1], make_config(tmp_path, market_scope="perp"))
    assert counts.market_scope == "perp"
    assert counts.rows_by_market == ROWS_BY_MARKET
    assert counts.trade_rows_by_market == TRADE_ROWS_BY_MARKET
    # null type is `(null)`, a real `(null)` and a real `(other)` are written in JSON quotes
    assert counts.rows_other_type == {"2025-01": {"transfer": 1, "(null)": 1, '"(null)"': 1, '"(other)"': 1}}
    printed = counts.print_filter.as_dict()
    assert printed["rows_read"] == 13
    assert printed["rows_kept"] == 2
    assert printed["rows_dropped_market"] == 6  # ids 7, 8, 9, 10, 11, 13
    assert printed["rows_not_trade"] == 4  # ids 2 to 5
    assert printed["rows_equal_accounts"] == 1  # id 12
    assert printed["rows_by_market_type"] == {"null_market_id": 2, "perp": 7, "spot": 3, "unlisted": 1}
    assert counts.rows_equal_accounts_by_month == {"2025-01": 1}
    assert counts.prints_kept == {"2025-01": 2}
    assert window.prints.id.tolist() == [1, 6]
    assert window.prints.market.tolist() == [1, 2]
    assert_count_identity(counts)


def test_the_other_scope_holds_only_listed_non_perp_and_unlisted_markets(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", {D1: scope_rows()})
    [window], counts = run_walk(tmp_path / "archive", [D1], make_config(tmp_path, market_scope="other"))
    assert counts.market_scope == "other"
    assert counts.rows_by_market == ROWS_BY_MARKET
    assert counts.trade_rows_by_market == TRADE_ROWS_BY_MARKET
    assert counts.rows_other_type == {"2025-01": {"transfer": 1}}  # id 8 only: ids 2 to 5 are perp, id 11 has no market
    printed = counts.print_filter.as_dict()
    # the pass saw ids 7, 8, 9 and 13: the spot rows (3) plus the unlisted one (1)
    assert (
        printed["rows_read"] == 4 == printed["rows_by_market_type"]["spot"] + printed["rows_by_market_type"]["unlisted"]
    )
    assert printed["rows_by_market_type"] == {"spot": 3, "unlisted": 1}
    assert printed["rows_dropped_market"] == 0
    assert printed["rows_not_trade"] == 1
    assert printed["rows_equal_accounts"] == 1  # id 13
    assert printed["rows_kept"] == 2
    assert counts.rows_equal_accounts_by_month == {"2025-01": 1}
    assert window.prints.id.tolist() == [7, 9]
    assert window.prints.market.tolist() == [3, 7]
    assert_count_identity(counts)


def test_trade_rows_by_market_counts_only_files_on_or_after_span_first(tmp_path: Path) -> None:
    write_files(
        tmp_path / "archive",
        {D0: [pr(D0, 1, micros(D0, 12)), pr(D0, 2, micros(D0, 13))], D1: [pr(D1, 3, B)]},
    )
    _, counts = run_walk(tmp_path / "archive", [D0, D1], make_config(tmp_path))
    assert counts.rows_by_market == {"1": 3}
    assert counts.trade_rows_by_market == {"1": 1}


def test_a_broken_clock_on_a_row_outside_the_scope_stops_nothing(tmp_path: Path) -> None:
    rows = [
        pr(D1, 1, B),
        pr(D1, 2, B + S, market=3, transaction_time=5),  # a spot row with an impossible clock
        pr(D1, 3, B + 2 * S, trade_type="transfer", transaction_time=5),  # a perp row that is not a trade
    ]
    write_files(tmp_path / "archive", {D1: rows})
    [window], _ = run_walk(tmp_path / "archive", [D1], make_config(tmp_path, market_scope="perp"))
    assert window.prints.id.tolist() == [1]
    with pytest.raises(DataError, match="1 row.s. with an event clock more than one day from the block time"):
        run_walk(tmp_path / "archive", [D1], make_config(tmp_path, market_scope="other"))


def test_an_arrow_error_on_a_fee_column_surfaces_as_a_reader_error_with_no_value(tmp_path: Path) -> None:
    # a fee column of a list type: `dictionary_encode` takes no nested type, so Arrow raises on the first use of the
    # column, in `checks.fee_keys`. The error must be the guard's (a class name, the file and the stage), never
    # Arrow's own text, which can carry a value.
    schema = pa.schema(
        [pa.field("maker_fee", pa.list_(pa.int64())) if f.name == "maker_fee" else f for f in WIDE_SCHEMA]
    )
    write_files(tmp_path / "archive", {D1: [pr(D1, 1, B, maker_fee=[7_777_777])]}, schema=schema)
    with pytest.raises(
        ReaderError, match=r"date=2025-01-20\.trades\.parquet: \w+ while reading the maker fee column"
    ) as caught:
        run_walk(tmp_path / "archive", [D1], make_config(tmp_path))
    assert "7777777" not in str(caught.value)
    assert caught.value.__cause__ is None


def test_counts_as_dict_is_json_ready_sorted_and_holds_no_account_id(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", {D1: scope_rows()})
    _, counts = run_walk(tmp_path / "archive", [D1], make_config(tmp_path))
    result = counts.as_dict()
    assert_json_ready(result)
    text = json.dumps(result)
    assert json.loads(text) == result
    assert_no_account_id(text)
    assert list(result["rows_by_market"]) == ["1", "2", "3", "7", "null"]
    assert result["market_scope"] == "perp" and result["complete"] is False and result["files_read"] == 1
    assert result["events_mixed"] == {}
    # rule 6 of lock draft 25: both counts are present and empty while no judged event is of class P
    assert result["events_p_by_fee"] == {} and result["events_p_fee_mixed"] == {}


def test_a_zero_count_is_absent_and_a_mixed_month_lists_every_kind(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", {D1: [pr(D1, 1, B, order=5), pr(D1, 2, B, order=5, taker_fee=20)]})
    _, counts = run_walk(tmp_path / "archive", [D1], make_config(tmp_path))
    result = counts.as_dict()
    assert result["events_mixed"] == {"2025-01": {"both": 0, "class": 1, "side": 0}}
    # the event starts with a print of class Z, so it is no event of class P, and it carries one key of P only
    assert result["events_p_by_fee"] == {} and result["events_p_fee_mixed"] == {}
    assert result["clock_missing_by_market"] == {} and result["x_after_hard_last"] == {}
    assert result["rows_other_type"] == {} and result["rows_equal_accounts_by_month"] == {}


# ---------------------------------------------------------------- the stops


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"id": None}, "id"),
        ({"is_maker_ask": None}, "is_maker_ask"),
        ({"bid_id": None}, "taker order id"),
        ({"id": None, "maker": 5, "taker": 5}, "id"),  # a row that the account rule would drop
        ({"x_us": None, "is_maker_ask": None}, "is_maker_ask"),  # a row that the clock rule would drop
        ({"ask_account_id": 0, "bid_id": None}, "taker order id"),  # a zero account
        ({"ask_account_id": None, "id": None}, "id"),  # a null account
    ],
    ids=["id", "flag", "taker order", "equal accounts", "null clock", "zero account", "null account"],
)
def test_a_null_required_field_on_a_trade_row_stops_the_perp_pass(
    tmp_path: Path, overrides: dict[str, Any], field: str
) -> None:
    args = dict(overrides)
    x = args.pop("x_us", B)
    rows = [pr(D1, 2, B + S), pr(D1, 1, x, **args)]
    stop(
        tmp_path,
        {D1: rows},
        rf"required-field stop of the perp scope, 1 trade row\(s\) with a null {field}, the read stops",
    )


def test_the_stop_counts_the_row_group_that_found_it(tmp_path: Path) -> None:
    rows = [pr(D1, 1, B, id=None), pr(D1, 2, B + S, id=None)]
    one_group = tmp_path / "one"
    write_day(one_group, D1, rows, schema=WIDE_SCHEMA)
    with pytest.raises(DataError, match=r"2 trade row\(s\) with a null id"):
        run_walk(one_group, [D1], make_config(tmp_path))
    two_groups = tmp_path / "two"
    write_day(two_groups, D1, rows, group=1, schema=WIDE_SCHEMA)
    with pytest.raises(DataError, match=r"1 trade row\(s\) with a null id"):
        run_walk(two_groups, [D1], make_config(tmp_path))


def test_the_side_rule_does_not_need_the_taker_order_id(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", {D1: [pr(D1, 1, B, bid_id=None), pr(D1, 2, B + S)]})
    [window], _ = run_walk(tmp_path / "archive", [D1], make_config(tmp_path, event_rule="side"))
    assert window.prints.id.tolist() == [1, 2]
    assert window.prints.taker_order.tolist() == [0, 700_002]
    stop(tmp_path / "again", {D1: [pr(D1, 1, B, bid_id=None)]}, "null taker order id", event_rule="order")


def test_a_null_field_on_a_row_that_is_not_a_trade_stops_nothing(tmp_path: Path) -> None:
    gone = pr(D1, 1, B, trade_type="transfer", id=None, is_maker_ask=None, bid_id=None)
    write_files(tmp_path / "archive", {D1: [gone, pr(D1, 2, B + S)]})
    [window], counts = run_walk(tmp_path / "archive", [D1], make_config(tmp_path))
    assert window.prints.id.tolist() == [2]
    assert counts.rows_other_type == {"2025-01": {"transfer": 1}}


def test_a_null_field_on_a_spot_row_stops_the_other_scope_only(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", {D1: [pr(D1, 1, B), pr(D1, 2, B + S, market=3, id=None)]})
    [window], _ = run_walk(tmp_path / "archive", [D1], make_config(tmp_path, market_scope="perp"))
    assert window.prints.id.tolist() == [1]
    with pytest.raises(
        DataError, match=r"required-field stop of the other scope, 1 trade row\(s\) with a null id"
    ) as caught:
        run_walk(tmp_path / "archive", [D1], make_config(tmp_path, market_scope="other"))
    assert_no_account_id(str(caught.value))


def test_a_market_id_outside_the_int32_range_stops_before_any_cast(tmp_path: Path) -> None:
    text = stop_int32(tmp_path / "high", 2**31)
    assert "2147483648" not in text
    stop_int32(tmp_path / "low", -(2**31) - 1)
    for market in (2**31 - 1, -(2**31)):
        root = tmp_path / f"ok{market}"
        write_files(root, {D1: [pr(D1, 1, B, market=market)]})
        types = {market: "perp"}
        [window], _ = run_walk(root, [D1], make_config(tmp_path), types=types)
        assert window.prints.market.tolist() == [market]
        assert window.prints.market.dtype == np.int32


def stop_int32(root: Path, market: int) -> str:
    write_files(root, {D1: [pr(D1, 1, B, market=market)]})
    with pytest.raises(
        DataError, match=r"1 print\(s\) with a market id outside the int32 range, the read stops"
    ) as caught:
        run_walk(root, [D1], make_config(root.parent), types={market: "perp"})
    return str(caught.value)


def test_only_the_remaining_prints_are_judged_for_the_int32_range(tmp_path: Path) -> None:
    big = 2**31
    write_files(tmp_path / "archive", {D1: [pr(D1, 1, None, market=big), pr(D1, 2, B)]})
    [window], counts = run_walk(tmp_path / "archive", [D1], make_config(tmp_path), types={**TYPES, big: "perp"})
    assert window.prints.id.tolist() == [2]
    assert counts.clock_missing_by_market == {"2025-01": {str(big): 1}}


def test_a_market_id_and_an_id_that_repeat_in_the_window_stop_the_pass(tmp_path: Path) -> None:
    match = r"duplicate stop, 1 print\(s\) share a market id and an id with another print of the window"
    stop(tmp_path / "files", {D1: [pr(D1, 5, B)], D2: [pr(D2, 5, micros(D2, 12))]}, match)
    stop(tmp_path / "file", {D1: [pr(D1, 5, B), pr(D1, 5, B + S)]}, match)
    # the same id in two markets is no repeat
    write_files(tmp_path / "ok", {D1: [pr(D1, 5, B), pr(D1, 5, B + S, market=2)]})
    [window], _ = run_walk(tmp_path / "ok", [D1], make_config(tmp_path))
    assert window.prints.market.tolist() == [1, 2]


# ---------------------------------------------------------------- the account codes


def three_accounts() -> dict[dt.date, list[dict[str, Any]]]:
    return {
        D1: [pr(D1, 1, B, maker=1, taker=2), pr(D1, 2, B + S, maker=3, taker=1)],
        D2: [pr(D2, 3, micros(D2, 12), maker=2, taker=3)],
    }


def test_account_codes_are_positions_in_the_sorted_index_and_equal_in_every_window(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", three_accounts())
    index = np.array([ACCOUNT + 1, ACCOUNT + 2, ACCOUNT + 3], dtype=np.int64)
    first, second = run_walk(tmp_path / "archive", [D1, D2], make_config(tmp_path, account_index=index))[0]
    for window in (first, second):
        assert window.prints.id.tolist() == [1, 2, 3]
        assert window.prints.maker_code.tolist() == [0, 2, 1]
        assert window.prints.taker_code.tolist() == [1, 0, 2]
        assert window.prints.maker_code.dtype == np.int32
    assert first.m_units.code.tolist() == [0, 2]  # the makers of ids 1 and 2
    assert first.t_units.code.tolist() == [1, 0]  # the takers of ids 1 and 2
    assert second.m_units.code.tolist() == [1]  # the maker of id 3
    assert second.t_units.code.tolist() == [2]
    # the index is only a position table: the accounts themselves stay in the window
    assert first.prints.maker_account.tolist() == [ACCOUNT + 1, ACCOUNT + 3, ACCOUNT + 2]


def test_without_an_index_every_code_is_minus_one(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", three_accounts())
    windows, _ = run_walk(tmp_path / "archive", [D1, D2], make_config(tmp_path))
    for window in windows:
        assert set(window.prints.maker_code.tolist()) == {-1}
        assert set(window.prints.taker_code.tolist()) == {-1}


def test_an_account_missing_from_the_index_stops_with_a_count_and_no_id(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", three_accounts())
    visited: list[dt.date] = []
    index = np.array([ACCOUNT + 1, ACCOUNT + 2], dtype=np.int64)
    with pytest.raises(DataError, match=r"1 print\(s\) hold an account id that is not in the account index") as caught:
        run_walk(
            tmp_path / "archive",
            [D1, D2],
            make_config(tmp_path, account_index=index),
            visit=lambda w: visited.append(w.centre),
        )
    assert_no_account_id(str(caught.value))
    assert visited == []
    with pytest.raises(DataError, match=r"2 print\(s\) hold an account id that is not in the account index"):
        run_walk(tmp_path / "archive", [D1, D2], make_config(tmp_path, account_index=np.zeros(0, dtype=np.int64)))


def test_collect_accounts_returns_the_sorted_distinct_accounts_of_kept_perp_prints_only(tmp_path: Path) -> None:
    rows = three_accounts()
    rows[D1] += [
        pr(D1, 21, B + 3 * S, maker=7, taker=7),  # equal accounts: dropped
        pr(D1, 20, B + 4 * S, market=3, maker=8, taker=1),  # a spot market
        pr(D1, 22, B + 5 * S, trade_type="transfer", maker=9, taker=1),  # not a trade
    ]
    write_files(tmp_path / "archive", rows)
    # an account_index on the config is ignored: it lacks two of the accounts and would stop a pass that used it
    config = make_config(tmp_path, account_index=np.array([ACCOUNT + 1], dtype=np.int64))
    found = skeleton.collect_accounts(tmp_path / "archive", TYPES, [D1, D2], config)
    assert found.dtype == np.int64
    assert found.tolist() == [ACCOUNT + 1, ACCOUNT + 2, ACCOUNT + 3]


def test_collect_accounts_refuses_the_other_scope(tmp_path: Path) -> None:
    write_files(tmp_path / "archive", three_accounts())
    with pytest.raises(ValueError, match="market_scope must be perp to collect the accounts"):
        skeleton.collect_accounts(tmp_path / "archive", TYPES, [D1, D2], make_config(tmp_path, market_scope="other"))
