"""Tests of horizon.zf1.density, part 1 (Part A2): the density record from a tally and from day files, the reader of the
spread record, the refusals, `density_problems` and the JSON types. Hand-computed fixtures: the weights are dyadic, so
every sum is exact in every order.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import math
from pathlib import Path
from typing import Any

import pytest

from horizon.zf1 import accumulate, data, density, lock, run
from horizon.zf1.data import DataError
from tests.test_horizon_zf1_a1b_support import D1, FEE_P, FEE_Z, W1, B, S, Scenario, block
from tests.test_horizon_zf1_a2_support import (
    CMD_WEEK,
    COUNTS,
    SPAN,
    WEEK,
    assert_native,
    chain,
    command_spread_rows,
    iso_week,
    make_entry,
    make_parameters,
    make_spread_record,
    make_tally,
    maker_pattern,
    spread_week,
    taker_pattern,
    units,
    write_json,
)

PERP = {1: "BTC", 2: "ETH"}


def build(rows: list[dict[str, Any]], minutes: dict[tuple[int, int], int], **override: Any) -> dict[str, Any]:
    args: dict[str, Any] = {"perp_symbols": PERP, "parameters": make_parameters(), "counts": COUNTS}
    args.update(override)
    return density.build_density(make_tally(rows), minutes, **args)


# ---------------------------------------------------------------- clauses (a) and (b), on tallies built directly


@pytest.mark.parametrize(
    ("judged", "covered", "holds"), [(5, 4, True), (100, 79, False), (100, 80, True), (0, 0, False), (1, 1, True)]
)
def test_clause_a_is_exact_integer_arithmetic_at_the_boundary(judged: int, covered: int, holds: bool) -> None:
    record = build([{"week": WEEK, "market": 1, "judged": judged, "covered": covered}], {(1, WEEK): 500})
    entry = record["entries"][0]
    assert entry["coverage_ok"] is holds
    assert entry["eligible"] is holds
    assert (entry["judged_prints"], entry["covered"]) == (judged, covered)


def test_clause_b_is_a_key_of_the_measured_spreads_and_a_key_without_a_row_is_counted_not_refused() -> None:
    rows = [
        {"week": WEEK, "market": 1, "judged": 10, "covered": 10},
        {"week": WEEK + 7, "market": 1, "judged": 10, "covered": 10},
    ]
    record = build(rows, {(1, WEEK): 600, (1, WEEK + 14): 700})
    first, second = record["entries"]
    assert (first["spread_minutes"], first["coverage_ok"], first["eligible"]) == (600, True, True)
    assert (second["spread_minutes"], second["coverage_ok"], second["eligible"]) == (None, True, False)
    assert record["eligible_count"] == 1
    # the key (1, WEEK + 14) has no row: counted once, no error
    assert record["spread_without_prints"] == 1
    assert build(rows, {})["spread_without_prints"] == 0
    assert build(rows, {})["eligible_count"] == 0


def test_a_spread_without_coverage_is_not_eligible_and_keeps_its_minutes() -> None:
    record = build([{"week": WEEK, "market": 1, "judged": 100, "covered": 79}], {(1, WEEK): 640})
    entry = record["entries"][0]
    assert (entry["coverage_ok"], entry["spread_minutes"], entry["eligible"]) == (False, 640, False)


# ---------------------------------------------------------------- from day files, through run_pass


def files_record(tmp_path: Path) -> tuple[dict[str, Any], accumulate.PassResult]:
    """Market 1: a chain of 20 prints (see the support module: 16 covered, one cell of each leg, W 4.0 and 3.75).
    Market 2: two M blocks, the first with units 201 (Z, +1), 202 (Z, -1), 203 (P, +1), 204 (P, -1) in the minute 12:00,
    the second two minutes later with 221 (Z, +1) and 222 (P, -1), and the reference prints of class OTHER. 10 judged
    prints, 4 covered (the reference prints only: nothing is before a unit). Two cells, `w = 1.0` and `0.5`."""
    fills = [
        *chain(D1, 1, 100, 20, B, maker=maker_pattern, taker=taker_pattern),
        *block(
            D1,
            B,
            ref_id=210,
            a=10_000,
            b=10_010,
            market=2,
            units=[
                (201, 0, 1, FEE_Z, 10_000),
                (202, 10, -1, FEE_Z, 10_020),
                (203, 20, 1, FEE_P, 10_030),
                (204, 30, -1, FEE_P, 10_040),
            ],
        ),
        *block(
            D1,
            B + 120 * S,
            ref_id=230,
            a=10_000,
            b=10_010,
            market=2,
            units=[(221, 0, 1, FEE_Z, 10_000), (222, 10, -1, FEE_P, 10_030)],
        ),
    ]
    result = Scenario(tmp_path, fills).free()
    minutes = {(1, W1): 500, (2, W1): 600, (1, W1 + 7): 700}
    record = density.build_density(
        result.tally,
        minutes,
        perp_symbols=PERP,
        parameters=make_parameters(),
        counts=result.skeleton_counts.as_dict(),
    )
    return record, result


def leg(n_def_z: int, n_def_p: int, cells: int, by_class: dict[str, int], weight: float) -> dict[str, Any]:
    return {
        "n_def_z": n_def_z,
        "n_def_p": n_def_p,
        "n_undef_z": 0,
        "n_undef_p": 0,
        "cells": cells,
        "units_by_class": by_class,
        "W": weight,
    }


def test_a_record_from_day_files_holds_the_counts_cells_and_weights_worked_out_by_hand(tmp_path: Path) -> None:
    record, result = files_record(tmp_path)
    assert W1 == WEEK and iso_week(0) == "2025-01-20"
    assert record["entries"] == [
        {
            "market_id": 1,
            "symbol": "BTC",
            "week_start": "2025-01-20",
            "judged_prints": 20,
            "covered": 16,
            "coverage_ok": True,
            "spread_minutes": 500,
            "eligible": True,
            "legs": {
                "M": leg(8, 8, 1, units(z=8, p=8, other=4), 4.0),
                "T": leg(10, 6, 1, units(z=10, p=6, other=4), 3.75),
            },
        },
        {
            "market_id": 2,
            "symbol": "ETH",
            "week_start": "2025-01-20",
            "judged_prints": 10,
            "covered": 4,
            "coverage_ok": False,
            "spread_minutes": 600,
            "eligible": False,
            "legs": {
                "M": leg(3, 3, 2, units(z=3, p=3, other=4), 1.5),
                "T": leg(0, 0, 0, units(other=10), 0.0),
            },
        },
    ]
    assert record["eligible_count"] == 1
    assert record["spread_without_prints"] == 1
    assert record["perp_markets"] == [[1, "BTC"], [2, "ETH"]]
    assert record["skeleton_counts"] == result.skeleton_counts.as_dict()
    assert record["parameters"] == make_parameters()
    assert set(record) == {
        "parameters",
        "perp_markets",
        "eligible_count",
        "spread_without_prints",
        "skeleton_counts",
        "entries",
    }
    assert_native(record)


def test_the_record_is_independent_of_its_inputs_after_it_is_built(tmp_path: Path) -> None:
    record, result = files_record(tmp_path)
    parameters, counts = make_parameters(), result.skeleton_counts.as_dict()
    again = density.build_density(
        result.tally, {(1, W1): 500, (2, W1): 600}, perp_symbols=PERP, parameters=parameters, counts=counts
    )
    parameters["event_rule"] = "side"
    counts["files_read"] = 99
    assert again["parameters"]["event_rule"] == "order"
    assert again["skeleton_counts"]["files_read"] == result.skeleton_counts.files_read
    assert record["spread_without_prints"] == 1 and again["spread_without_prints"] == 0


def test_the_parameters_hold_every_value_the_record_used() -> None:
    sets = {"P": ["20"], "PLUS": ["50"], "ADV": ["7"]}
    assert make_parameters(excluded_months=("2025-03", "2025-02")) == {
        "span_first": "2025-01-20",
        "excluded_months": ["2025-02", "2025-03"],
        "first_day": "2025-01-19",
        "last_day": "2026-06-30",
        "event_rule": "order",
        "d_z_us": 300_000,
        "d_p_by_fee": {"20": 140_000},
        "stale_us": lock.STALE_US,
        "h_us": lock.H_US,
        "minute_us": lock.MINUTE_US,
        "cover_min": "4/5",
        "spread_min_minutes": lock.SPREAD_MIN_MINUTES,
        "clock_column": "transaction_time",
        "clock_unit": "us",
        "maker_fee_column": "maker_fee",
        "taker_fee_column": "taker_fee",
        "fee_sets": {"maker": sets, "taker": sets},
        "sets_sha256": "a" * 64,
        "markets_sha256": "b" * 64,
        "spread_record_sha256": "c" * 64,
        "package_digest": "d" * 64,
    }
    assert_native(make_parameters())
    assert SPAN == dt.date(2025, 1, 20)


# ---------------------------------------------------------------- the reader of the spread record


MARKETS_SHA = "f" * 64


def reader_args(**override: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "markets_sha256": MARKETS_SHA,
        "perp_ids": {1, 2},
        "span_first": dt.date(2026, 6, 22),
        "excluded_months": (),
        "last_judged_sunday": dt.date(2026, 6, 28),
    }
    args.update(override)
    return args


def write_spread(
    tmp_path: Path, rows: list[dict[str, Any]] | None = None, name: str = "spread.json", **record_args: Any
) -> tuple[Path, str]:
    record = make_spread_record(MARKETS_SHA, command_spread_rows() if rows is None else rows, **record_args)
    path = tmp_path / name
    return path, write_json(path, record)


def test_the_reader_keeps_the_judged_weeks_that_have_a_spread_and_only_their_minutes(tmp_path: Path) -> None:
    path, sha = write_spread(tmp_path)
    kept = run.read_spread_minutes(path, sha, **reader_args())
    assert kept == {(1, CMD_WEEK): 9_001, (2, CMD_WEEK): 8_002, (2, CMD_WEEK + 7): 777}
    assert all(type(market) is int and type(week) is int and type(n) is int for (market, week), n in kept.items())
    # the spread rows that stay out: not a judged week, or no spread
    assert run.read_spread_minutes(path, f" {sha.upper()}\n", **reader_args()) == kept
    rows = [spread_week(1, "2026-06-15", 9_003, 4.5, judged=False), spread_week(1, "2026-06-29", 120, None)]
    path, sha = write_spread(tmp_path, rows, "none.json")
    assert run.read_spread_minutes(path, sha, **reader_args()) == {}


def test_the_reader_accepts_the_same_months_in_another_order(tmp_path: Path) -> None:
    path, sha = write_spread(tmp_path, excluded_months=("2026-05", "2026-03"))
    kept = run.read_spread_minutes(path, sha, **reader_args(excluded_months=("2026-03", "2026-05")))
    assert (1, CMD_WEEK) in kept
    with pytest.raises(DataError, match=r"arguments\.excluded_months"):
        run.read_spread_minutes(path, sha, **reader_args(excluded_months=("2026-03",)))


def test_the_reader_refuses_a_sha256_that_differs(tmp_path: Path) -> None:
    path, sha = write_spread(tmp_path)
    with pytest.raises(DataError, match="the sha256 differs"):
        run.read_spread_minutes(path, "0" * 64, **reader_args())
    # the bytes read are the bytes hashed: a file changed after its hash was taken is refused
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(DataError, match="the sha256 differs"):
        run.read_spread_minutes(path, sha, **reader_args())


@pytest.mark.parametrize(
    ("override", "match"),
    [
        ({"markets_sha256": "0" * 64}, "markets_sha256"),
        ({"span_first": dt.date(2026, 6, 15)}, r"arguments\.span_first"),
        ({"excluded_months": ("2026-03",)}, r"arguments\.excluded_months"),
        ({"last_judged_sunday": dt.date(2026, 6, 21)}, r"arguments\.last_judged_sunday"),
    ],
)
def test_the_reader_refuses_an_argument_that_differs_from_the_record(
    tmp_path: Path, override: dict[str, Any], match: str
) -> None:
    path, sha = write_spread(tmp_path)
    with pytest.raises(DataError, match=match):
        run.read_spread_minutes(path, sha, **reader_args(**override))


@pytest.mark.parametrize("minimum", [400, 500.0, True, "500", None])
def test_the_reader_refuses_a_spread_min_minutes_that_differs_from_the_lock(tmp_path: Path, minimum: Any) -> None:
    path, sha = write_spread(tmp_path, spread_min_minutes=minimum)
    with pytest.raises(DataError, match=r"arguments\.spread_min_minutes"):
        run.read_spread_minutes(path, sha, **reader_args())
    assert lock.SPREAD_MIN_MINUTES == 500


@pytest.mark.parametrize(
    ("rows", "match"),
    [
        ([spread_week(1, "2026-06-22", 9_001, 3.5), spread_week(1, "2026-06-22", 9_001, 3.5)], "occurs twice"),
        ([spread_week(1, "2026-06-22", 9_001, 3.5), spread_week(1, "2026-06-22", 9_002, None)], "occurs twice"),
        ([spread_week(3, "2026-06-22", 9_001, 3.5)], "not a perp market"),
        ([spread_week("1", "2026-06-22", 9_001, 3.5)], "not a perp market"),
        ([spread_week(True, "2026-06-22", 9_001, 3.5)], "not a perp market"),
        ([spread_week(1, "2026-06-22", 9_001.0, 3.5)], "minutes value is not an int"),
        ([spread_week(1, "2026-06-22", True, 3.5)], "minutes value is not an int"),
        ([spread_week(1, "2026-06-22", "9001", 3.5)], "minutes value is not an int"),
        ([spread_week(1, "2026-06-22", 9_001, 3.5, judged=1)], "judged_week value is not a bool"),
        ([spread_week(1, "June 22", 9_001, 3.5)], "week_start is not an ISO date"),
        ([spread_week(1, "2026-06-22", 600, None)], "S_kv is null"),
        ([spread_week(1, "2026-06-22", 500, None)], "S_kv is null"),
        ([spread_week(1, "2026-06-22", 499, 3.5)], "S_kv is null"),
    ],
)
def test_the_reader_refuses_a_row_that_is_wrong_and_names_the_field_without_a_value(
    tmp_path: Path, rows: list[dict[str, Any]], match: str
) -> None:
    path, sha = write_spread(tmp_path, rows)
    with pytest.raises(DataError, match=match) as info:
        run.read_spread_minutes(path, sha, **reader_args())
    for value in ("9001", "9002", "499", "3.5", "600"):
        assert value not in str(info.value)


def test_the_reader_accepts_the_minimum_and_refuses_a_record_of_the_wrong_shape(tmp_path: Path) -> None:
    path, sha = write_spread(tmp_path, [spread_week(2, "2026-06-22", 500, 3.5)])
    assert run.read_spread_minutes(path, sha, **reader_args()) == {(2, CMD_WEEK): 500}
    for payload in ([], {"arguments": {}}, {"arguments": {}, "market_weeks": {}}):
        bad = tmp_path / "bad.json"
        with pytest.raises(DataError, match="arguments or market_weeks"):
            run.read_spread_minutes(bad, write_json(bad, payload), **reader_args())
    broken = tmp_path / "broken.json"
    broken.write_bytes(b"{not json")
    with pytest.raises(DataError, match="not valid JSON"):
        run.read_spread_minutes(broken, data.sha256_bytes(b"{not json"), **reader_args())


# ---------------------------------------------------------------- refusals of build_density


def test_build_density_refuses_a_measured_spread_that_is_not_what_it_says() -> None:
    rows = [{"week": WEEK, "market": 1, "judged": 10, "covered": 10}]
    for minutes in (
        {(1, WEEK + 1): 600},  # not a Monday
        {(1, WEEK): lock.SPREAD_MIN_MINUTES - 1},  # fewer minutes than a measured spread needs
        {(1, WEEK): 600.0},
        {(1, WEEK): True},
        {("1", WEEK): 600},
        {(1.0, WEEK): 600},
        {(1, WEEK, 0): 600},
        {1: 600},
        {(True, WEEK): 600},
    ):
        with pytest.raises(ValueError) as info:
            build(rows, minutes)  # type: ignore[arg-type]
        assert not any(ch.isdigit() for ch in str(info.value)), str(info.value)
    with pytest.raises(ValueError, match="Monday"):
        build(rows, {(1, WEEK + 1): 600})
    with pytest.raises(ValueError, match="at least the minutes of a measured spread"):
        build(rows, {(1, WEEK): 499})
    with pytest.raises(ValueError, match="pairs of integers"):
        build(rows, {("1", WEEK): 600})  # type: ignore[dict-item]
    assert build(rows, {(1, WEEK): lock.SPREAD_MIN_MINUTES})["eligible_count"] == 1


def test_build_density_refuses_a_market_that_is_not_a_perp_and_a_tally_of_the_other_scope() -> None:
    with pytest.raises(ValueError, match="not a perp market") as info:
        build([{"week": WEEK, "market": 9, "judged": 1, "covered": 1}], {})
    assert "9" not in str(info.value)
    with pytest.raises(ValueError, match="perp_symbols"):
        build([], {}, perp_symbols={"1": "BTC"})
    with pytest.raises(ValueError, match="scope perp"):
        density.build_density(
            make_tally([], scope="other"), {}, perp_symbols=PERP, parameters=make_parameters(), counts=COUNTS
        )
    with pytest.raises(ValueError, match="scope perp"):
        density.build_density(
            make_tally([{"week": WEEK, "market": 1, "judged": 1, "covered": 1}], scope="other"),
            {},
            perp_symbols=PERP,
            parameters=make_parameters(),
            counts=COUNTS,
        )


def test_an_empty_tally_gives_an_empty_record() -> None:
    record = build([], {})
    assert (
        record["entries"] == [] and record["eligible_count"] == 0 and record["perp_markets"] == [[1, "BTC"], [2, "ETH"]]
    )
    assert density.eligible_market_weeks(record) == frozenset()


# ---------------------------------------------------------------- eligible_market_weeks and the JSON types


def test_eligible_market_weeks_returns_exactly_the_eligible_pairs_as_ints() -> None:
    entries = [
        make_entry(1, "BTC", 0),
        make_entry(1, "BTC", 1, eligible=False),
        make_entry(2, "ETH", 0, eligible=False),
        make_entry(2, "ETH", 1),
        make_entry(3, "SOL", 2),
    ]
    eligible = density.eligible_market_weeks({"entries": entries})
    assert eligible == frozenset({(1, WEEK), (2, WEEK + 7), (3, WEEK + 14)})
    assert isinstance(eligible, frozenset)
    assert all(type(market) is int and type(week) is int for market, week in eligible)
    assert density.eligible_market_weeks({"entries": []}) == frozenset()


def test_the_record_equals_itself_after_a_round_trip_through_json(tmp_path: Path) -> None:
    record, _ = files_record(tmp_path)
    assert json.loads(json.dumps(record)) == record
    record["c5"] = {"clause_b": "x"}
    assert json.loads(json.dumps(record, sort_keys=True, indent=1, allow_nan=False)) == record


# ---------------------------------------------------------------- density_problems


def one(texts: tuple[str, ...]) -> str:
    assert len(texts) == 1, texts
    return texts[0]


def test_a_record_has_no_problem_with_itself_or_with_its_json_copy(tmp_path: Path) -> None:
    record, _ = files_record(tmp_path)
    assert density.density_problems(record, record) == ()
    assert density.density_problems(json.loads(json.dumps(record)), record) == ()
    assert density.density_problems(record, json.loads(json.dumps(record))) == ()


def test_a_changed_parameter_is_named_without_its_value(tmp_path: Path) -> None:
    record, _ = files_record(tmp_path)
    changed = copy.deepcopy(record)
    changed["parameters"]["event_rule"] = "side"
    assert density.density_problems(record, changed) == ("parameter event_rule differs",)
    changed = copy.deepcopy(record)
    changed["parameters"]["d_z_us"] = 123_457
    changed["parameters"]["excluded_months"] = ["2025-02"]
    changed["parameters"]["fee_sets"]["maker"]["P"] = ["99.5"]
    texts = density.density_problems(record, changed)
    assert texts == (
        "parameter d_z_us differs",
        "parameter excluded_months differs",
        "parameter fee_sets differs",
    )
    for text in texts:
        for value in ("123457", "2025-02", "99.5", "20"):
            assert value not in text


def test_a_changed_count_eligible_units_or_weight_names_the_field_the_market_and_the_week(tmp_path: Path) -> None:
    record, _ = files_record(tmp_path)
    where = "entry of market 1 week 2025-01-20: "

    def changed(edit: Any) -> dict[str, Any]:
        copy_ = copy.deepcopy(record)
        edit(copy_["entries"][0])
        return copy_

    def bump_cells(entry: dict[str, Any]) -> None:
        entry["legs"]["M"]["cells"] += 1

    def clear_eligible(entry: dict[str, Any]) -> None:
        entry["eligible"] = False

    def bump_units(entry: dict[str, Any]) -> None:
        entry["legs"]["T"]["units_by_class"]["Z"] += 1

    def last_bit(entry: dict[str, Any]) -> None:
        entry["legs"]["M"]["W"] = math.nextafter(entry["legs"]["M"]["W"], math.inf)

    def drop_leg_field(entry: dict[str, Any]) -> None:
        del entry["legs"]["T"]["n_def_p"]

    def drop_leg(entry: dict[str, Any]) -> None:
        del entry["legs"]["T"]

    def symbol(entry: dict[str, Any]) -> None:
        entry["symbol"] = "SOL"

    expected = {
        bump_cells: "legs.M.cells differs",
        clear_eligible: "eligible differs",
        bump_units: "legs.T.units_by_class differs",
        last_bit: "legs.M.W differs",
        drop_leg_field: "legs.T.n_def_p differs",
        drop_leg: "legs.T differs",
        symbol: "symbol differs",
    }
    for edit, text in expected.items():
        assert density.density_problems(record, changed(edit)) == (where + text,), text
        assert density.density_problems(changed(edit), record) == (where + text,), text
    # a weight that differs in its last bit is a difference, and an int is not a float
    int_weight = copy.deepcopy(record)
    int_weight["entries"][0]["legs"]["M"]["W"] = 4
    assert density.density_problems(record, int_weight) == (where + "legs.M.W differs",)


def test_a_missing_and_an_extra_entry_are_named_with_their_market_and_week(tmp_path: Path) -> None:
    record, _ = files_record(tmp_path)
    fewer = copy.deepcopy(record)
    del fewer["entries"][1]
    assert density.density_problems(record, fewer) == (
        "entry of market 2 week 2025-01-20 is missing from the recomputed record",
    )
    assert density.density_problems(fewer, record) == ("entry of market 2 week 2025-01-20 is not in the frozen record",)
    more = copy.deepcopy(record)
    more["entries"].append(make_entry(1, "BTC", 1))
    assert density.density_problems(record, more) == ("entry of market 1 week 2025-01-27 is not in the frozen record",)


def test_the_same_entries_in_another_order_are_named_and_nothing_else_differs(tmp_path: Path) -> None:
    record, _ = files_record(tmp_path)
    assert [(e["market_id"], e["week_start"]) for e in record["entries"]] == [
        (1, "2025-01-20"),
        (2, "2025-01-20"),
    ]
    swapped = copy.deepcopy(record)
    swapped["entries"].reverse()
    assert density.density_problems(record, swapped) == ("entries order differs",)
    assert density.density_problems(swapped, record) == ("entries order differs",)
    assert density.density_problems(swapped, swapped) == ()


def test_an_entry_twice_in_one_record_is_named_with_its_market_and_week_and_the_record(tmp_path: Path) -> None:
    record, _ = files_record(tmp_path)
    twice = copy.deepcopy(record)
    twice["entries"].append(copy.deepcopy(twice["entries"][0]))
    assert density.density_problems(twice, record) == (
        "entry duplicated in the frozen record: market 1 week 2025-01-20",
    )
    assert density.density_problems(record, twice) == (
        "entry duplicated in the recomputed record: market 1 week 2025-01-20",
    )
    for text in density.density_problems(twice, record) + density.density_problems(record, twice):
        assert "entries order differs" not in text


def test_a_changed_perp_list_count_or_skeleton_count_is_named_without_a_value(tmp_path: Path) -> None:
    record, _ = files_record(tmp_path)
    changed = copy.deepcopy(record)
    changed["perp_markets"].append([3, "SOL"])
    assert density.density_problems(record, changed) == ("perp_markets differs",)
    changed = copy.deepcopy(record)
    changed["skeleton_counts"]["files_read"] += 1
    assert density.density_problems(record, changed) == ("skeleton_counts differs",)
    changed = copy.deepcopy(record)
    changed["skeleton_counts"]["prints_kept"] = {"2025-01": 777}
    text = one(density.density_problems(record, changed))
    assert text == "skeleton_counts differs" and "2025-01" not in text and "777" not in text
    changed = copy.deepcopy(record)
    changed["eligible_count"] += 1
    changed["spread_without_prints"] += 1
    assert density.density_problems(record, changed) == ("eligible_count differs", "spread_without_prints differs")


def test_the_digests_and_the_c5_section_are_not_compared(tmp_path: Path) -> None:
    record, _ = files_record(tmp_path)
    changed = copy.deepcopy(record)
    for name in ("package_digest", "sets_sha256", "spread_record_sha256"):
        changed["parameters"][name] = "9" * 64
    changed["c5"] = {"trade_rows": 1}
    assert density.density_problems(record, changed) == ()
    assert density.density_problems(changed, record) == ()
    # the markets file's hash is compared: it is a parameter that binds the record to its input
    changed["parameters"]["markets_sha256"] = "9" * 64
    assert density.density_problems(record, changed) == ("parameter markets_sha256 differs",)
    # the other parameters that the digests stand beside are compared too
    assert set(density.IGNORED_PARAMETERS) == {"package_digest", "sets_sha256", "spread_record_sha256"}
    assert set(density.IGNORED_FIELDS) == {"c5"}
