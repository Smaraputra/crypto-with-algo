"""Tests of horizon.zf1.density, part 2 (Part A2): the share table of check C8 and the counts of check C5. Hand-built
records with dyadic weights, so every share is exact. The records hold no spread value: the table is a function of them.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from horizon.zf1 import density, estimate, lock
from horizon.zf1.data import DataError
from tests.test_horizon_zf1_a1_skeleton_support import TYPES
from tests.test_horizon_zf1_a1b_support import D1, B, Scenario
from tests.test_horizon_zf1_a2_support import (
    WEEK,
    assert_native,
    cell_leg,
    chain,
    iso_week,
    leg_entry,
    make_entry,
    make_record,
    make_tally,
    units,
)

TABLE_KEYS = {"non_crypto", "non_crypto_source", "lock_non_crypto", "min_cells_week", "min_weeks", "legs"}
LEG_KEYS = {
    "weeks",
    "kept_weeks",
    "kept_week_count",
    "meets_min_weeks",
    "markets_ever_eligible",
    "units_by_class",
    "kept_weight",
    "share_reason",
    "share_btc",
    "share_eth",
    "share_non_crypto",
    "largest_markets",
    "mean_week_share",
}
WEEK_KEYS = {
    "week_start",
    "eligible_markets",
    "usable_cells",
    "kept",
    "weight",
    "market_shares",
    "btc_eth_share",
    "share_reason",
}


def both(cells: int, weight: float) -> dict[str, Any]:
    """The keyword arguments of `make_entry` for the same leg in M and T."""
    return {"m": cell_leg(cells, weight), "t": cell_leg(cells, weight)}


def table_of(entries: list[dict[str, Any]], non_crypto: dict[int, str] | None = None) -> dict[str, Any]:
    return density.build_share_table(make_record(entries), non_crypto={} if non_crypto is None else non_crypto)


# ---------------------------------------------------------------- the week is kept from 5,000 usable cells


@pytest.mark.parametrize(("cells", "kept"), [(4_999, False), (5_000, True)])
def test_a_week_is_kept_from_exactly_the_minimum_of_cells(cells: int, kept: bool) -> None:
    table = table_of([make_entry(1, "BTC", 0, **both(cells, 1.0))])
    assert lock.MIN_CELLS_WEEK == 5_000
    for leg in ("M", "T"):
        part = table["legs"][leg]
        assert part["weeks"] == [
            {
                "week_start": iso_week(0),
                "eligible_markets": {"count": 1, "ids": [1]},
                "usable_cells": cells,
                "kept": kept,
                "weight": 1.0,
                "market_shares": [[1, 1.0]],
                "btc_eth_share": 1.0,
                "share_reason": None,
            }
        ]
        assert part["kept_weeks"] == ([iso_week(0)] if kept else [])
        assert part["kept_week_count"] == int(kept)
        assert part["meets_min_weeks"] is False
        assert part["markets_ever_eligible"] == [1]
        assert part["kept_weight"] == (1.0 if kept else 0.0)
        assert part["share_reason"] == (None if kept else "no weight")
        assert part["share_btc"] == (1.0 if kept else None)
        assert part["share_eth"] == (0.0 if kept else None)
        assert part["share_non_crypto"] == (0.0 if kept else None)
        assert part["largest_markets"] == ([[1, 1.0]] if kept else [])
        assert part["mean_week_share"] == ([[1, 1.0]] if kept else None)


def test_the_cells_of_a_week_are_summed_over_its_eligible_markets() -> None:
    kept = table_of([make_entry(1, "BTC", 0, **both(2_500, 1.0)), make_entry(2, "ETH", 0, **both(2_500, 1.0))])
    short = table_of([make_entry(1, "BTC", 0, **both(2_499, 1.0)), make_entry(2, "ETH", 0, **both(2_500, 1.0))])
    assert kept["legs"]["M"]["weeks"][0]["usable_cells"] == 5_000
    assert kept["legs"]["M"]["weeks"][0]["kept"] is True
    assert short["legs"]["M"]["weeks"][0]["usable_cells"] == 4_999
    assert short["legs"]["M"]["weeks"][0]["kept"] is False


def test_a_market_that_is_not_eligible_enters_no_week_no_cell_and_no_share() -> None:
    entries = [
        make_entry(1, "BTC", 0, **both(5_000, 2.0)),
        make_entry(4, "XRP", 0, eligible=False, **both(5_000, 100.0)),
    ]
    table = table_of(entries)
    part = table["legs"]["M"]
    assert part["weeks"][0]["eligible_markets"] == {"count": 1, "ids": [1]}
    assert part["weeks"][0]["usable_cells"] == 5_000
    assert part["weeks"][0]["market_shares"] == [[1, 1.0]]
    assert part["markets_ever_eligible"] == [1]
    assert part["kept_weight"] == 2.0
    assert part["largest_markets"] == [[1, 1.0]]
    assert part["units_by_class"]["all_eligible"] == units(z=5_000, p=5_000)


def test_a_week_that_holds_no_eligible_market_is_not_listed() -> None:
    table = table_of([make_entry(1, "BTC", 0, eligible=False, **both(5_000, 1.0))])
    assert table["legs"]["M"]["weeks"] == []
    assert table["legs"]["M"]["kept_weeks"] == []
    assert table["legs"]["M"]["markets_ever_eligible"] == []
    assert table_of([])["legs"]["T"]["weeks"] == []


# ---------------------------------------------------------------- shares over the span, worked out by hand


def three_markets() -> list[dict[str, Any]]:
    """Weeks 0 and 1 are kept (6,000 cells each), week 2 is not (100 cells). Leg M weights: week 0 BTC 3.0, ETH 1.0, SOL
    4.0 (total 8.0), week 1 BTC 2.0, ETH 1.0, SOL 5.0 (total 8.0), week 2 BTC 0.5. Leg T weights: 1.0, 1.0, 2.0 in both
    kept weeks, week 2 BTC 0.5. Market 4 is not eligible. The entries are not in (week, market) order."""
    rows = [
        (0, 1, "BTC", 3.0, 1.0),
        (0, 2, "ETH", 1.0, 1.0),
        (0, 3, "SOL", 4.0, 2.0),
        (1, 1, "BTC", 2.0, 1.0),
        (1, 2, "ETH", 1.0, 1.0),
        (1, 3, "SOL", 5.0, 2.0),
    ]
    entries = [
        make_entry(market, symbol, week, m=cell_leg(2_000, w_m), t=cell_leg(2_000, w_t))
        for week, market, symbol, w_m, w_t in rows
    ]
    entries.append(make_entry(1, "BTC", 2, m=cell_leg(100, 0.5), t=cell_leg(100, 0.5)))
    entries.append(make_entry(4, "XRP", 0, eligible=False, m=cell_leg(9_999, 64.0), t=cell_leg(9_999, 64.0)))
    return list(reversed(entries))


def test_the_span_shares_are_the_exact_fractions_of_the_total_weight_of_the_kept_weeks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lock, "NON_CRYPTO", None)
    table = table_of(three_markets(), {3: "SOL"})
    assert set(table) == TABLE_KEYS
    assert table["non_crypto"] == {"3": "SOL"}
    assert table["non_crypto_source"] == "argument"
    assert table["lock_non_crypto"] == "unfilled"
    assert (table["min_cells_week"], table["min_weeks"]) == (5_000, 12)
    assert set(table["legs"]) == {"M", "T"}
    m, t = table["legs"]["M"], table["legs"]["T"]
    assert set(m) == LEG_KEYS and set(t) == LEG_KEYS
    for part in (m, t):
        assert part["kept_weeks"] == [iso_week(0), iso_week(1)]
        assert part["kept_week_count"] == 2
        assert part["meets_min_weeks"] is False
        assert part["markets_ever_eligible"] == [1, 2, 3]
        assert part["share_reason"] is None
        assert part["units_by_class"] == {
            "kept_weeks": units(z=12_000, p=12_000),
            "all_eligible": units(z=12_100, p=12_100),
        }
    # leg M: BTC 5 of 16, ETH 2 of 16, SOL 9 of 16
    assert m["kept_weight"] == 16.0
    assert (m["share_btc"], m["share_eth"], m["share_non_crypto"]) == (0.3125, 0.125, 0.5625)
    assert m["largest_markets"] == [[3, 0.5625], [1, 0.3125], [2, 0.125]]
    # the mean of the weekly shares: SOL (0.5 + 0.625) / 2, BTC (0.375 + 0.25) / 2, ETH (0.125 + 0.125) / 2
    assert m["mean_week_share"] == [[3, 0.5625], [1, 0.3125], [2, 0.125]]
    # leg T: BTC 2 of 8, ETH 2 of 8, SOL 4 of 8, and the tie of BTC and ETH goes to the smaller id
    assert t["kept_weight"] == 8.0
    assert (t["share_btc"], t["share_eth"], t["share_non_crypto"]) == (0.25, 0.25, 0.5)
    assert t["largest_markets"] == [[3, 0.5], [1, 0.25], [2, 0.25]]
    assert t["mean_week_share"] == [[3, 0.5], [1, 0.25], [2, 0.25]]


def test_the_mean_week_share_counts_a_kept_week_where_a_market_has_no_row_as_zero() -> None:
    # BTC alone in week 0 and ETH alone in week 1, both weeks kept: each market holds the whole of one week
    table = table_of(
        [
            make_entry(1, "BTC", 0, **both(5_000, 1.0)),
            make_entry(2, "ETH", 1, **both(5_000, 3.0)),
        ]
    )
    for leg in ("M", "T"):
        assert table["legs"][leg]["mean_week_share"] == [[1, 0.5], [2, 0.5]]


def test_the_weeks_hold_the_exact_shares_of_each_market_in_the_order_of_the_market_ids() -> None:
    table = table_of(three_markets(), {3: "SOL"})
    assert table["legs"]["M"]["weeks"] == [
        {
            "week_start": iso_week(0),
            "eligible_markets": {"count": 3, "ids": [1, 2, 3]},
            "usable_cells": 6_000,
            "kept": True,
            "weight": 8.0,
            "market_shares": [[1, 0.375], [2, 0.125], [3, 0.5]],
            "btc_eth_share": 0.5,
            "share_reason": None,
        },
        {
            "week_start": iso_week(1),
            "eligible_markets": {"count": 3, "ids": [1, 2, 3]},
            "usable_cells": 6_000,
            "kept": True,
            "weight": 8.0,
            "market_shares": [[1, 0.25], [2, 0.125], [3, 0.625]],
            "btc_eth_share": 0.375,
            "share_reason": None,
        },
        {
            "week_start": iso_week(2),
            "eligible_markets": {"count": 1, "ids": [1]},
            "usable_cells": 100,
            "kept": False,
            "weight": 0.5,
            "market_shares": [[1, 1.0]],
            "btc_eth_share": 1.0,
            "share_reason": None,
        },
    ]
    assert [set(week) for week in table["legs"]["T"]["weeks"]] == [WEEK_KEYS] * 3
    assert table["legs"]["T"]["weeks"][0]["market_shares"] == [[1, 0.25], [2, 0.25], [3, 0.5]]
    assert table["legs"]["T"]["weeks"][0]["btc_eth_share"] == 0.5


def test_the_table_does_not_change_its_record_and_does_not_depend_on_the_order_of_the_entries() -> None:
    entries = three_markets()
    record = make_record(entries)
    before = copy.deepcopy(record)
    table = density.build_share_table(record, non_crypto={3: "SOL"})
    assert record == before
    assert density.build_share_table(
        make_record(sorted(entries, key=lambda e: e["symbol"])), non_crypto={3: "SOL"}
    ) == (table)
    assert json.loads(json.dumps(table)) == table
    assert_native(table)


def test_a_tie_in_the_weight_goes_to_the_smaller_market_id() -> None:
    entries = [
        make_entry(5, "AAA", 0, **both(2_000, 4.0)),
        make_entry(2, "BBB", 0, **both(2_000, 4.0)),
        make_entry(9, "CCC", 0, **both(2_000, 8.0)),
    ]
    assert table_of(entries)["legs"]["M"]["largest_markets"] == [[9, 0.5], [2, 0.25], [5, 0.25]]


def test_the_largest_markets_are_the_five_largest_only() -> None:
    entries = [make_entry(i, f"S{i}", 0, **both(1_000, float(i))) for i in range(1, 8)]
    expected = [[7, 7 / 28.0], [6, 6 / 28.0], [5, 5 / 28.0], [4, 4 / 28.0], [3, 3 / 28.0]]
    part = table_of(entries)["legs"]["T"]
    assert part["largest_markets"] == expected
    assert part["markets_ever_eligible"] == [1, 2, 3, 4, 5, 6, 7]
    assert part["kept_weight"] == 28.0
    assert density.C8_TOP_MARKETS == 5


def test_the_largest_markets_hold_a_market_with_units_of_the_leg_and_no_other() -> None:
    """Market 2 has only undefined units in leg M (no cell, no weight) and market 3 has no unit of class Z or P there:
    market 2 is listed with the share 0.0, market 3 is not listed. Both are in the week's shares."""
    entries = [
        make_entry(1, "BTC", 0, m=cell_leg(5_000, 2.0), t=cell_leg(5_000, 2.0)),
        make_entry(2, "ETH", 0, m=leg_entry(n_undef_z=2, n_undef_p=2), t=leg_entry()),
        make_entry(3, "SOL", 0, m=leg_entry(other=4), t=leg_entry(other=4)),
    ]
    table = table_of(entries)
    m, t = table["legs"]["M"], table["legs"]["T"]
    assert m["largest_markets"] == [[1, 1.0], [2, 0.0]]
    assert t["largest_markets"] == [[1, 1.0]]
    assert m["weeks"][0]["market_shares"] == [[1, 1.0], [2, 0.0], [3, 0.0]]
    assert m["units_by_class"]["kept_weeks"] == units(z=5_002, p=5_002, other=4)
    assert t["units_by_class"]["kept_weeks"] == units(z=5_000, p=5_000, other=4)


def test_a_share_of_no_weight_is_null_with_the_reason_and_never_zero() -> None:
    entries = [make_entry(1, "BTC", 0, m=leg_entry(), t=leg_entry()), make_entry(2, "ETH", 0, **both(5_000, 2.0))]
    m = table_of(entries)["legs"]["M"]
    assert m["weeks"][0]["weight"] == 2.0 and m["weeks"][0]["share_reason"] is None
    assert m["weeks"][0]["market_shares"] == [[1, 0.0], [2, 1.0]]
    empty = table_of([make_entry(1, "BTC", 0, m=leg_entry(), t=leg_entry())])["legs"]["M"]
    assert empty["weeks"] == [
        {
            "week_start": iso_week(0),
            "eligible_markets": {"count": 1, "ids": [1]},
            "usable_cells": 0,
            "kept": False,
            "weight": 0.0,
            "market_shares": [[1, None]],
            "btc_eth_share": None,
            "share_reason": "no weight",
        }
    ]
    assert empty["kept_weight"] == 0.0 and empty["share_reason"] == "no weight"
    assert (empty["share_btc"], empty["share_eth"], empty["share_non_crypto"]) == (None, None, None)
    assert empty["largest_markets"] == []
    assert empty["mean_week_share"] is None


@pytest.mark.parametrize(("weeks", "meets"), [(11, False), (12, True)])
def test_the_span_needs_twelve_kept_weeks(weeks: int, meets: bool) -> None:
    entries = [make_entry(1, "BTC", i, **both(5_000, 1.0)) for i in range(weeks)]
    part = table_of(entries)["legs"]["M"]
    assert part["kept_week_count"] == weeks
    assert part["kept_weeks"] == [iso_week(i) for i in range(weeks)]
    assert part["meets_min_weeks"] is meets
    assert lock.MIN_WEEKS == 12


# ---------------------------------------------------------------- the five largest are estimate.most_weight


def test_the_five_largest_markets_equal_estimate_most_weight_on_the_same_rows_for_both_legs() -> None:
    """Non-dyadic weights, seven markets, three kept weeks and one week that is not kept (huge weights). In week 1
    market 3 is not eligible (a huge weight, left out). In week 2 market 6 has no Z or P unit in leg T only (a weight
    of 5.0 in that leg, left out of its ranking). The `Sums` is built here from the kept eligible entries, not by
    `density`."""
    base = {1: 0.1, 2: 0.2, 3: 0.7, 4: 0.3, 5: 0.05, 6: 0.4, 7: 0.6}
    symbols = {1: "BTC", 2: "ETH", 3: "SOL", 4: "XRP", 5: "ADA", 6: "DOG", 7: "LTC"}
    kept_indexes = [0, 1, 2]
    entries: list[dict[str, Any]] = []
    placed: list[tuple[int, dict[str, Any]]] = []  # (week index, entry) of the entries that the table must rank
    for index in range(4):
        cells = 1_000 if index in kept_indexes else 100
        for market, weight in base.items():
            eligible = not (index == 1 and market == 3)
            weight_m = 50.0 if not eligible else weight * (index + 1) if index in kept_indexes else 9.9
            weight_t = base[8 - market] * (index + 1) if index in kept_indexes else 9.9
            leg_t = cell_leg(cells, weight_t)
            if index == 2 and market == 6:
                leg_t = leg_entry(cells, 5.0)
            entry = make_entry(market, symbols[market], index, eligible=eligible, m=cell_leg(cells, weight_m), t=leg_t)
            entries.append(entry)
            if eligible and index in kept_indexes:
                placed.append((index, entry))
    table = table_of(entries)
    kept_week_numbers = [WEEK + 7 * index for index in kept_indexes]
    seen: list[list[list[Any]]] = []
    for leg in ("M", "T"):
        rows = [
            (index, entry)
            for index, entry in placed
            if entry["legs"][leg]["n_def_z"] + entry["legs"][leg]["n_def_p"] > 0
        ]
        assert len(rows) == len(placed) - (1 if leg == "T" else 0)
        sums = estimate.Sums(
            week=np.array([WEEK + 7 * index for index, _ in rows], dtype=np.int64),
            market=np.array([entry["market_id"] for _, entry in rows], dtype=np.int64),
            sum_wd=np.zeros(len(rows), dtype=np.float64),
            sum_w=np.array([entry["legs"][leg]["W"] for _, entry in rows], dtype=np.float64),
            cells=np.array([entry["legs"][leg]["cells"] for _, entry in rows], dtype=np.int64),
            s_star=np.ones(len(rows), dtype=np.float64),
            n_def_a=np.array([entry["legs"][leg]["n_def_z"] for _, entry in rows], dtype=np.int64),
            n_def_b=np.array([entry["legs"][leg]["n_def_p"] for _, entry in rows], dtype=np.int64),
            n_undef_a=np.array([entry["legs"][leg]["n_undef_z"] for _, entry in rows], dtype=np.int64),
            n_undef_b=np.array([entry["legs"][leg]["n_undef_p"] for _, entry in rows], dtype=np.int64),
            sum_clip_a=np.zeros(len(rows), dtype=np.float64),
            sum_clip_b=np.zeros(len(rows), dtype=np.float64),
        )
        expected = [list(pair) for pair in estimate.most_weight(sums, kept_week_numbers, 5)]
        part = table["legs"][leg]
        assert part["kept_weeks"] == [iso_week(index) for index in kept_indexes]
        assert len(expected) == 5
        assert part["largest_markets"] == expected
        seen.append(part["largest_markets"])
    # the two legs hold different weights, so the equality above is not one list compared with itself
    assert seen[0] != seen[1]


# ---------------------------------------------------------------- the non-crypto argument


def test_the_non_crypto_markets_must_be_perps_of_the_record_with_their_symbols() -> None:
    entries = [make_entry(1, "BTC", 0, **both(5_000, 1.0)), make_entry(3, "SOL", 0, **both(5_000, 1.0))]
    record = make_record(entries)
    for bad in ({7: "SOL"}, {3: "ETH"}, {"3": "SOL"}, {True: "BTC"}, {3.0: "SOL"}):
        with pytest.raises(ValueError) as info:
            density.build_share_table(record, non_crypto=bad)  # type: ignore[arg-type]
        assert not any(ch.isdigit() for ch in str(info.value)), str(info.value)
    with pytest.raises(ValueError, match="not a perp market"):
        density.build_share_table(record, non_crypto={7: "SOL"})
    with pytest.raises(ValueError, match="symbol that differs"):
        density.build_share_table(record, non_crypto={3: "ETH"})
    # a perp market that is not eligible anywhere may be named
    ineligible = make_record([make_entry(1, "BTC", 0, **both(5_000, 1.0)), make_entry(3, "SOL", 0, eligible=False)])
    assert density.build_share_table(ineligible, non_crypto={3: "SOL"})["non_crypto"] == {"3": "SOL"}


def test_the_table_says_whether_the_lock_names_the_same_non_crypto_markets(monkeypatch: pytest.MonkeyPatch) -> None:
    entries = [make_entry(1, "BTC", 0, **both(5_000, 1.0)), make_entry(3, "SOL", 0, **both(5_000, 1.0))]
    monkeypatch.setattr(lock, "NON_CRYPTO", None)
    assert table_of(entries, {3: "SOL"})["lock_non_crypto"] == "unfilled"
    monkeypatch.setattr(lock, "NON_CRYPTO", {3: "SOL"})
    assert table_of(entries, {3: "SOL"})["lock_non_crypto"] == "equal"
    assert table_of(entries, {})["lock_non_crypto"] == "differs"
    assert table_of(entries, {1: "BTC"})["lock_non_crypto"] == "differs"
    monkeypatch.setattr(lock, "NON_CRYPTO", {})
    assert table_of(entries, {})["lock_non_crypto"] == "equal"


# ---------------------------------------------------------------- check C5, the counts


PERP_TYPES = {1: "perp", 2: "perp", 3: "spot", 4: "spot"}


def counts_of(rows: dict[str, int]) -> dict[str, Any]:
    return {"trade_rows_by_market": rows}


STOPPED = DataError("required-field stop: file label, stage, field, count")
STOPPED_PASS = {"stopped": True, "text": "required-field stop: file label, stage, field, count"}


def test_exactly_one_percent_is_not_above_and_one_more_row_is() -> None:
    at = density.c5_counts(counts_of({"1": 9_800, "3": 100, "77": 100}), STOPPED, PERP_TYPES)
    assert at == {
        "trade_rows": 10_000,
        "perp": {"rows": 9_800, "markets": {"1": 9_800, "2": 0}},
        "other_types": {
            "spot": {
                "rows": 100,
                "markets": {"3": 100, "4": 0},
                "above_one_percent": False,
                "markets_above_one_percent": [],
            }
        },
        "unlisted": {"rows": 100, "markets": {"77": 100}, "above_one_percent": False, "markets_above_one_percent": []},
        "null_rows": 0,
        "other_pass": STOPPED_PASS,
        "clause_b": "not testable: the spread record holds perp markets only",
    }
    above = density.c5_counts(counts_of({"1": 9_801, "3": 101, "77": 101}), STOPPED, PERP_TYPES)
    assert above["trade_rows"] == 10_003
    assert above["other_types"]["spot"] == {
        "rows": 101,
        "markets": {"3": 101, "4": 0},
        "above_one_percent": True,
        "markets_above_one_percent": [3],
    }
    assert above["unlisted"] == {
        "rows": 101,
        "markets": {"77": 101},
        "above_one_percent": True,
        "markets_above_one_percent": [77],
    }


def test_a_type_can_be_above_one_percent_while_no_market_of_it_is() -> None:
    result = density.c5_counts(counts_of({"1": 9_880, "3": 60, "4": 60}), STOPPED, PERP_TYPES)
    assert result["trade_rows"] == 10_000
    assert result["other_types"]["spot"] == {
        "rows": 120,
        "markets": {"3": 60, "4": 60},
        "above_one_percent": True,
        "markets_above_one_percent": [],
    }
    assert result["unlisted"] == {
        "rows": 0,
        "markets": {},
        "above_one_percent": False,
        "markets_above_one_percent": [],
    }


def test_the_null_key_is_counted_in_the_denominator_and_written_apart() -> None:
    with_null = density.c5_counts(counts_of({"1": 9_800, "3": 100, "null": 100}), STOPPED, PERP_TYPES)
    assert with_null["trade_rows"] == 10_000
    assert with_null["null_rows"] == 100
    assert with_null["other_types"]["spot"]["above_one_percent"] is False
    assert "null" not in with_null["perp"]["markets"] and "null" not in with_null["unlisted"]["markets"]
    without = density.c5_counts(counts_of({"1": 9_800, "3": 100}), STOPPED, PERP_TYPES)
    assert without["trade_rows"] == 9_900 and without["null_rows"] == 0
    assert without["other_types"]["spot"]["above_one_percent"] is True


def test_every_listed_market_is_written_with_its_count_zeros_included() -> None:
    result = density.c5_counts(counts_of({"1": 5}), STOPPED, PERP_TYPES)
    assert result["perp"] == {"rows": 5, "markets": {"1": 5, "2": 0}}
    assert result["other_types"]["spot"]["markets"] == {"3": 0, "4": 0}
    assert result["trade_rows"] == 5
    assert result["other_types"]["spot"]["above_one_percent"] is False
    only_perp = density.c5_counts(counts_of({"1": 5}), STOPPED, {1: "perp", 2: "perp"})
    assert only_perp["other_types"] == {}
    several = density.c5_counts(counts_of({}), STOPPED, {1: "perp", 3: "spot", 5: "future", 6: "spot"})
    assert list(several["other_types"]) == ["future", "spot"]
    assert several["other_types"]["spot"]["markets"] == {"3": 0, "6": 0}
    assert several["trade_rows"] == 0


def test_a_key_that_is_not_a_market_id_is_refused_without_its_text() -> None:
    with pytest.raises(ValueError) as info:
        density.c5_counts(counts_of({"abc": 5}), STOPPED, PERP_TYPES)
    assert "abc" not in str(info.value)


def test_the_other_pass_of_a_tally_lists_every_market_week_and_the_markets_that_meet_clause_a() -> None:
    rows = [
        {"week": WEEK, "market": 3, "judged": 5, "covered": 4},
        {"week": WEEK, "market": 4, "judged": 4, "covered": 3},
        {"week": WEEK, "market": 77, "judged": 5, "covered": 4},
        {"week": WEEK + 7, "market": 4, "judged": 5, "covered": 4},
    ]
    result = density.c5_counts(counts_of({"1": 5}), make_tally(rows, scope="other"), PERP_TYPES)
    assert result["other_pass"] == {
        "stopped": False,
        "market_weeks": [
            {
                "market_id": 3,
                "market_type": "spot",
                "week_start": iso_week(0),
                "judged_prints": 5,
                "covered": 4,
                "coverage_ok": True,
            },
            {
                "market_id": 4,
                "market_type": "spot",
                "week_start": iso_week(0),
                "judged_prints": 4,
                "covered": 3,
                "coverage_ok": False,
            },
            {
                "market_id": 77,
                "market_type": "unlisted",
                "week_start": iso_week(0),
                "judged_prints": 5,
                "covered": 4,
                "coverage_ok": True,
            },
            {
                "market_id": 4,
                "market_type": "spot",
                "week_start": iso_week(1),
                "judged_prints": 5,
                "covered": 4,
                "coverage_ok": True,
            },
        ],
        "markets_meeting_clause_a": [3, 4, 77],
    }
    assert_native(result)
    assert json.loads(json.dumps(result)) == result


def test_the_other_pass_refuses_a_perp_market_a_tally_of_the_other_scope_and_anything_else() -> None:
    with pytest.raises(ValueError, match="holds a perp market"):
        density.c5_counts(
            counts_of({}), make_tally([{"week": WEEK, "market": 1, "judged": 1, "covered": 1}], "other"), PERP_TYPES
        )
    with pytest.raises(ValueError, match="scope other"):
        density.c5_counts(counts_of({}), make_tally([]), PERP_TYPES)
    with pytest.raises(ValueError, match="other_result"):
        density.c5_counts(counts_of({}), None, PERP_TYPES)  # type: ignore[arg-type]


def test_the_other_pass_of_a_real_scan_of_the_other_scope(tmp_path: Path) -> None:
    """Spot market 3 with 20 prints (16 covered, clause (a) holds), spot market 4 with 16 (12 covered, it does not) and
    market 77, not in the markets file, with 20 (it holds)."""
    fills = [
        *chain(D1, 3, 300, 20, B),
        *chain(D1, 4, 400, 16, B),
        *chain(D1, 77, 700, 20, B),
    ]
    scenario = Scenario(tmp_path, fills, market_scope="other")
    result = scenario.free()
    summary = density.c5_counts(result.skeleton_counts.as_dict(), result.tally, TYPES)
    assert summary["other_pass"]["market_weeks"] == [
        {
            "market_id": 3,
            "market_type": "spot",
            "week_start": iso_week(0),
            "judged_prints": 20,
            "covered": 16,
            "coverage_ok": True,
        },
        {
            "market_id": 4,
            "market_type": "spot",
            "week_start": iso_week(0),
            "judged_prints": 16,
            "covered": 12,
            "coverage_ok": False,
        },
        {
            "market_id": 77,
            "market_type": "unlisted",
            "week_start": iso_week(0),
            "judged_prints": 20,
            "covered": 16,
            "coverage_ok": True,
        },
    ]
    assert summary["other_pass"]["markets_meeting_clause_a"] == [3, 77]
    assert summary["trade_rows"] == 56
    assert summary["perp"] == {"rows": 0, "markets": {"1": 0, "2": 0}}
    assert summary["other_types"]["spot"] == {
        "rows": 36,
        "markets": {"3": 20, "4": 16},
        "above_one_percent": True,
        "markets_above_one_percent": [3, 4],
    }
    assert summary["unlisted"] == {
        "rows": 20,
        "markets": {"77": 20},
        "above_one_percent": True,
        "markets_above_one_percent": [77],
    }
