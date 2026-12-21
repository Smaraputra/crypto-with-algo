"""Tests of `accounts` (check C7) as lock draft 12 reads it: a missing id is null or 0, sentinels by rank and share,
coverage, and the per-class concentration over prints.

One file of 202 rows, built by hand: 200 perp trade rows, a spot row and a liquidation row. Every figure is counted on
paper from the groups below (a sentinel needs 2 of the 200 rows, that is 1%).
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any

import pytest

from horizon.zf1 import checks
from tests.test_horizon_zf1_a0_support import day_ms, field_kwargs, load_markets, pr, with_clock
from tests.test_horizon_zf1_checks import write_day

DAY = dt.date(2025, 1, 20)  # SPAN_FIRST


def build_rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    # S1: the heavy maker 777, fee value 20 (class P), ten rows
    rows += [pr((777, 20), (1000 + k, 0)) for k in range(10)]
    # S2: the heavy taker 888, fee value 50 (class PLUS), four rows
    rows += [pr((2000 + k, 0), (888, 50)) for k in range(4)]
    # S3: the maker 999 twice, exactly 1% of 200 rows, so a sentinel. 555 once, not one
    rows += [pr((999, 0), (3000 + k, 0)) for k in range(2)]
    rows += [pr((555, 0), (3100, 0))]
    # the rows with a missing or equal id (9 rows, none of them a print)
    rows += [pr((None, 0), (5000 + k, 0)) for k in range(3)]
    rows += [pr((6000 + k, 0), (0, 0)) for k in range(2)]
    rows += [pr((0, 0), (0, 0), is_maker_ask=None)]  # both 0: a zero row and not an equal-ids row
    rows += [pr((4000 + k, 0), (4000 + k, 0)) for k in range(2)]  # equal and not 0
    rows += [pr((None, 0), (0, 0))]  # one null and one 0 counts as null
    # N1: a null maker fee on the day before SPAN_FIRST, class NULL_BEFORE_SPAN
    rows += [pr((7000 + k, None), (8000 + k, 0), x_abs_ms=day_ms(DAY) - 500) for k in range(3)]
    rows += [pr((7100, 0), (8100, 0), is_maker_ask=None)]  # N2: no side
    rows += [pr((7200, 0), (8200, 0), transaction_time=None)]  # N3: no clock, so not a print
    rows += [pr((10_000 + k, 0), (20_000 + k, 0)) for k in range(169)]  # N5: the plain rows
    rows += [{"market_id": 3}, {"trade_type": "liquidation"}]  # not in the population
    return rows


def run_accounts(tmp_path: Path) -> dict[str, Any]:
    root = tmp_path / "archive"
    write_day(root, DAY, with_clock(DAY, build_rows()))
    return checks.check_accounts(root, [DAY], load_markets(tmp_path), **field_kwargs(tmp_path))


def conc(fills: int, accounts: int, largest: int, top_ten: int) -> dict[str, Any]:
    return {
        "fills": fills,
        "accounts": accounts,
        "largest_account_share": pytest.approx(largest / fills),
        "top_ten_accounts_share": pytest.approx(top_ten / fills),
    }


def test_the_fixture_has_the_rows_the_figures_assume() -> None:
    rows = build_rows()
    assert len(rows) == 202
    perp = [r for r in rows if r.get("market_id", 1) != 3 and r.get("trade_type", "trade") == "trade"]
    assert len(perp) == 200


def test_a_missing_id_is_null_or_zero_and_each_has_its_own_count(tmp_path: Path) -> None:
    out = run_accounts(tmp_path)
    month = out["by_month"]["2025-01"]
    assert month["perp_trade_rows"] == 200
    assert month["rows_dropped_null_account"] == 4  # three null asks and the row with a null ask and a 0 bid
    assert month["rows_dropped_zero_account"] == 3  # two 0 bids and the row with both ids 0
    assert month["rows_with_equal_account_ids"] == 2  # the both-0 row is not one of them
    assert month["ask_account_id"]["null_share"] == 4 / 200 and month["bid_account_id"]["null_share"] == 0.0
    assert month["ask_account_id"]["zero_share"] == 1 / 200 and month["bid_account_id"]["zero_share"] == 4 / 200
    # stage A's figure keeps its definition: the most repeated id of a column counts a 0 id as a value
    assert month["ask_account_id"]["most_repeated_value_share"] == 10 / 200
    assert month["bid_account_id"]["most_repeated_value_share"] == 4 / 200
    assert out["print_filter"]["rows_read"] == 202 and out["print_filter"]["rows_kept"] == 200
    assert out["print_filter"]["rows_dropped_market"] == 1 and out["print_filter"]["rows_not_trade"] == 1


def test_coverage_is_the_share_of_rows_whose_two_ids_are_present_and_differ(tmp_path: Path) -> None:
    month = run_accounts(tmp_path)["by_month"]["2025-01"]
    # 200 rows less 4 null, 3 zero and 2 equal. The rows of the sentinels count as present
    assert month["coverage_rows"] == 191 and month["coverage"] == 191 / 200
    assert month["perp_trade_rows"] == 200


def test_a_sentinel_is_listed_by_rank_and_share_with_no_id_and_a_zero_id_is_never_one(tmp_path: Path) -> None:
    out = run_accounts(tmp_path)
    sentinels = out["by_month"]["2025-01"]["sentinels"]
    # 777 (10 rows), 999 (2 rows, exactly 1%) and 888 (4 rows). The id 0 holds 4 bid rows, 2%, and is not a sentinel
    assert sentinels["ask_account_id"] == {
        "list": [{"rank": 1, "share": 10 / 200}, {"rank": 2, "share": 2 / 200}, {"rank": 3, "share": 0.0}],
        "repeated_sentinel_share": 12 / 200,
    }
    assert sentinels["bid_account_id"] == {
        "list": [{"rank": 1, "share": 4 / 200}, {"rank": 2, "share": 0.0}, {"rank": 3, "share": 0.0}],
        "repeated_sentinel_share": 4 / 200,
    }
    text = json.dumps(out)
    for fixture_id in ("777", "888", "999", "555"):
        assert f'"{fixture_id}"' not in text and f": {fixture_id}," not in text


def test_the_edge_of_the_one_percent_line_is_inclusive_and_below_it_is_not_a_sentinel(tmp_path: Path) -> None:
    sentinels = run_accounts(tmp_path)["by_month"]["2025-01"]["sentinels"]["ask_account_id"]["list"]
    # 999 holds 2 of 200 rows (1%) and is in, 555 holds 1 (0.5%) and is out: the list has three entries, not four
    assert len(sentinels) == 3


def test_the_concentration_by_class_is_over_prints_with_the_classes_of_the_fee_class_rule(tmp_path: Path) -> None:
    by_class = run_accounts(tmp_path)["by_month"]["2025-01"]["class_concentration"]
    assert set(by_class) == {"maker", "taker"}
    # prints: 190 rows with two ids present and different and a side, less the row with no clock
    assert by_class["maker"] == {
        "P": conc(10, 1, 10, 10),
        "Z": conc(176, 175, 2, 11),
        "NULL_BEFORE_SPAN": conc(3, 3, 1, 3),
    }
    assert by_class["taker"] == {"Z": conc(185, 185, 1, 10), "PLUS": conc(4, 1, 4, 4)}
    assert sum(v["fills"] for v in by_class["maker"].values()) == 189


def test_the_concentration_by_fee_value_keeps_its_rows_and_only_drops_a_zero_id(tmp_path: Path) -> None:
    by_value = run_accounts(tmp_path)["by_month"]["2025-01"]["fee_value_concentration"]
    # these rows have two ids present and different and a side: the row without a clock is still in
    assert by_value["maker"] == {"20": conc(10, 1, 10, 10), "0": conc(177, 176, 2, 11), "(null)": conc(3, 3, 1, 3)}
    assert by_value["taker"] == {"0": conc(186, 186, 1, 10), "50": conc(4, 1, 4, 4)}


def test_prints_without_side_keeps_its_stage_a_meaning_of_equal_ids(tmp_path: Path) -> None:
    out = run_accounts(tmp_path)
    # the row with no side and normal ids counts. The both-0 row has no side either, and as stage A reads equal ids
    # (both present and equal, a 0 included) it stays out
    assert out["prints_without_side"] == 1


def test_the_record_carries_the_arguments_that_make_it_reproducible(tmp_path: Path) -> None:
    out = run_accounts(tmp_path)
    assert out["span_first"] == "2025-01-20" and out["clock_unit"] == "us" and out["clock_column"] == "transaction_time"
    assert len(out["sets_sha256"]) == 64
