"""Part A0 step 3: an account id of 0 is a missing id, like null, in the print filter and in `fees` and `clock`."""

from __future__ import annotations

import datetime as dt
import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from horizon.zf1 import checks, data
from tests.test_horizon_zf1_checks import write_day

D1 = dt.date(2025, 1, 20)
JAN31 = dt.date(2025, 1, 31)
FEB1 = dt.date(2025, 2, 1)
MARKETS = {1: ("BTC", "perp"), 2: ("ETH", "perp"), 3: ("BTC/USDC", "spot")}


@pytest.fixture
def markets(tmp_path: Path) -> dict[str, Any]:
    path = tmp_path / "markets.json"
    path.write_text(
        json.dumps({"order_books": [{"market_id": i, "symbol": s, "market_type": t} for i, (s, t) in MARKETS.items()]})
    )
    return data.read_markets(path)[0]


def test_a_zero_id_row_is_dropped_and_counted_under_its_own_key(tmp_path: Path, markets: dict[str, Any]) -> None:
    rows: list[dict[str, Any]] = [
        {},  # kept
        {"ask_account_id": 0},  # zero
        {"bid_account_id": 0},  # zero
        {"ask_account_id": 0, "bid_account_id": 0},  # zero, and not an equal-ids row
        {"ask_account_id": None, "bid_account_id": 0},  # one null and one 0 counts as null
        {"ask_account_id": 0, "bid_account_id": None},  # the same the other way round
        {"ask_account_id": 7, "bid_account_id": 7},  # equal and not 0
        {},  # kept
    ]
    write_day(tmp_path, D1, rows)
    table = next(data.read_day(tmp_path, D1, list(data.PRINT_FILTER_COLUMNS)))
    types = data.market_types(markets)
    keep, counts = data.filter_prints(table, types, perp_only=True)
    assert keep.tolist() == [True, False, False, False, False, False, False, True]
    assert counts.rows_dropped_zero_account == {"2025-01": 3}
    assert counts.rows_dropped_null_account == {"2025-01": 2}
    assert counts.rows_equal_accounts == 1 and counts.rows_kept == 2
    as_dict = counts.as_dict()
    assert as_dict["rows_dropped_zero_account"] == {"2025-01": 3} and as_dict["rows_dropped_zero_account_total"] == 3
    assert as_dict["rows_dropped_null_account_total"] == 2


def test_the_c7_path_applies_neither_account_rule(tmp_path: Path, markets: dict[str, Any]) -> None:
    write_day(
        tmp_path, D1, [{}, {"ask_account_id": 0}, {"ask_account_id": 0, "bid_account_id": 0}, {"bid_account_id": None}]
    )
    table = next(data.read_day(tmp_path, D1, list(data.PRINT_FILTER_COLUMNS)))
    keep, counts = data.filter_prints(table, data.market_types(markets), perp_only=True, drop_equal_accounts=False)
    assert keep.tolist() == [True] * 4
    assert not counts.rows_dropped_zero_account and not counts.rows_dropped_null_account
    assert counts.rows_equal_accounts == 0
    assert counts.as_dict()["rows_dropped_zero_account_total"] == 0


def test_counts_of_zero_id_rows_add_up_across_files() -> None:
    a, b = data.PrintCounts(), data.PrintCounts()
    a.rows_dropped_zero_account.update(Counter({"2025-01": 2}))
    b.rows_dropped_zero_account.update(Counter({"2025-01": 1, "2025-02": 4}))
    a.add(b)
    assert a.as_dict()["rows_dropped_zero_account"] == {"2025-01": 3, "2025-02": 4}
    assert a.as_dict()["rows_dropped_zero_account_total"] == 7


def test_a_zero_id_row_is_dropped_in_fees_and_in_clock_and_counted_per_month(
    tmp_path: Path, markets: dict[str, Any]
) -> None:
    write_day(tmp_path, JAN31, [{}, {"ask_account_id": 0}, {"ask_account_id": None, "bid_account_id": 0}])
    write_day(tmp_path, FEB1, [{"bid_account_id": 0}, {"ask_account_id": 0, "bid_account_id": 0}, {}])
    fees = checks.check_fees(tmp_path, [JAN31, FEB1], markets)
    assert fees["print_filter"]["rows_dropped_zero_account"] == {"2025-01": 1, "2025-02": 2}
    assert fees["print_filter"]["rows_dropped_zero_account_total"] == 3
    assert fees["print_filter"]["rows_dropped_null_account"] == {"2025-01": 1}
    assert fees["print_filter"]["rows_equal_accounts"] == 0 and fees["print_filter"]["rows_kept"] == 2
    assert fees["perp_prints"] == 2
    clock = checks.check_clock(tmp_path, [JAN31, FEB1], markets)
    assert clock["print_filter"]["rows_dropped_zero_account"] == {"2025-01": 1, "2025-02": 2}
    assert clock["by_month"]["2025-01"]["prints"] == 1 and clock["by_month"]["2025-02"]["prints"] == 1
