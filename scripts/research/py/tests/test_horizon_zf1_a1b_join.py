"""Tests of horizon.zf1.accumulate, part 3 (Part A1b): the price join and its stops, the jumps, and the refusals.

A stop of the join names its stage, the field and a count and never a value: the fixtures use ids (7001 and others),
prices (10005 and others) and an account id that no text may hold. The jump fixtures use prices whose ratio sits at
exactly 5 (no jump) and just above it (a jump). No test could be run where this file was written: the lead runs them.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest

from horizon.zf1 import accumulate
from tests.test_horizon_zf1_a1_skeleton_support import ACCOUNT, micros
from tests.test_horizon_zf1_a1b_support import (
    D1,
    D2,
    D3,
    FEE_Z,
    W1,
    B,
    Book,
    S,
    Scenario,
    file_prices,
    fill,
)

LEAKS = ("7001", "7002", "7003", "10005", "10015", str(ACCOUNT + 1), str(ACCOUNT + 2))


def stop_scenario(tmp_path: Path) -> Scenario:
    """Two prints of market 1 (ids 7001, 7002) and one of market 2 (id 7003), all in the file of D1."""
    return Scenario(
        tmp_path,
        [
            fill(D1, 7001, B, 10_005, market=1, side=1, maker_fee=FEE_Z),
            fill(D1, 7002, B + S, 10_015, market=1, side=-1),
            fill(D1, 7003, B, 20_000, market=2, side=1),
        ],
    )


def with_rows(
    scenario: Scenario, change: Callable[[list[tuple[int, int, float | None]]], list[tuple[int, int, float | None]]]
) -> accumulate.PassResult:
    """A priced pass whose source returns the rows of D1 after `change`."""
    base = {day: [(m, i, v) for (m, i), v in sorted(rows.items())] for day, rows in scenario.prices.items()}

    def source(day: object) -> accumulate.FilePrices:
        return file_prices(change(list(base[day])))  # type: ignore[index]

    return scenario.priced({}, source)


def assert_stop(info: pytest.ExceptionInfo[accumulate.DataError], *words: str) -> None:
    text = str(info.value)
    assert "price join stop" in text
    for word in words:
        assert word in text
    for leak in LEAKS:
        assert leak not in text, leak


# ---------------------------------------------------------------- the stops


def test_a_repeated_market_and_id_in_a_file_stops_without_naming_a_value(tmp_path: Path) -> None:
    with pytest.raises(accumulate.DataError) as info:
        with_rows(stop_scenario(tmp_path), lambda rows: [*rows, (1, 7001, 10_005)])
    assert_stop(info, "repeat")


def test_the_same_id_in_another_market_is_not_a_repeat(tmp_path: Path) -> None:
    result = with_rows(stop_scenario(tmp_path), lambda rows: [*rows, (2, 7001, 20_001)])
    assert result.complete is False
    assert result.jumps is not None


def test_a_null_value_stops_without_naming_a_value(tmp_path: Path) -> None:
    with pytest.raises(accumulate.DataError) as info:
        with_rows(
            stop_scenario(tmp_path),
            lambda rows: [(m, i, None if (m, i) == (1, 7001) else v) for m, i, v in rows],
        )
    assert_stop(info, "null value")


@pytest.mark.parametrize("bad", [0.0, -5.0, math.inf, -math.inf, math.nan])
def test_a_value_that_is_not_finite_or_not_above_zero_stops_without_naming_it(tmp_path: Path, bad: float) -> None:
    with pytest.raises(accumulate.DataError) as info:
        with_rows(
            stop_scenario(tmp_path),
            lambda rows: [(m, i, bad if (m, i) == (1, 7002) else v) for m, i, v in rows],
        )
    assert_stop(info, "not finite or is at or below zero")


def test_a_print_with_no_row_in_the_source_stops_and_counts_it(tmp_path: Path) -> None:
    with pytest.raises(accumulate.DataError) as info:
        with_rows(stop_scenario(tmp_path), lambda rows: [r for r in rows if (r[0], r[1]) != (1, 7002)])
    assert_stop(info, "1 print(s) with no row")


def test_a_market_the_source_does_not_return_stops_every_print_of_it(tmp_path: Path) -> None:
    with pytest.raises(accumulate.DataError) as info:
        with_rows(stop_scenario(tmp_path), lambda rows: [r for r in rows if r[0] != 1])
    assert_stop(info, "2 print(s) with no row")


# ---------------------------------------------------------------- when the source is asked


def test_the_source_is_asked_once_per_day_of_the_list_in_date_order(tmp_path: Path) -> None:
    fills = [
        fill(D1, 1, micros(D1, 12), 10_000, side=1, maker_fee=FEE_Z),
        fill(D2, 2, micros(D2, 12), 10_010, side=-1),
        fill(D3, 3, micros(D3, 12), 10_020, side=1),
    ]
    scenario = Scenario(tmp_path, fills)
    book = Book(scenario.prices)
    result = scenario.priced({}, book)
    assert book.calls == [D1, D2, D3]
    assert result.tally.market.tolist() == [1]


def test_a_day_whose_only_print_is_dropped_is_still_asked_once_and_may_return_no_row(tmp_path: Path) -> None:
    # the print of D2 has the same account on both sides, so the skeleton drops it
    fills = [
        fill(D1, 1, micros(D1, 12), 10_000, side=1, maker_fee=FEE_Z),
        fill(D2, 2, micros(D2, 12), 10_010, side=-1, maker=1, taker=1),
    ]
    scenario = Scenario(tmp_path, fills)
    book = Book(scenario.prices)
    asked: list[object] = []

    def source(day: object) -> accumulate.FilePrices:
        asked.append(day)
        return file_prices([]) if day == D2 else book(day)  # type: ignore[arg-type]

    scenario.priced({}, source)
    assert asked == [D1, D2]


def test_a_null_row_in_the_file_of_a_day_with_no_print_still_stops(tmp_path: Path) -> None:
    fills = [
        fill(D1, 1, micros(D1, 12), 10_000, side=1, maker_fee=FEE_Z),
        fill(D2, 2, micros(D2, 12), 10_010, side=-1, maker=1, taker=1),
    ]
    scenario = Scenario(tmp_path, fills)
    book = Book(scenario.prices)

    def source(day: object) -> accumulate.FilePrices:
        return file_prices([(1, 99, None)]) if day == D2 else book(day)  # type: ignore[arg-type]

    with pytest.raises(accumulate.DataError) as info:
        scenario.priced({}, source)
    assert_stop(info, "null value")


# ---------------------------------------------------------------- the jumps


def test_a_ratio_of_exactly_five_is_no_jump_and_just_above_five_is_one(tmp_path: Path) -> None:
    # market 1: 100, 500 (ratio 5.0), 2505 (5.01, a jump), 501 (2505 / 501 = 5.0), 100 (501 / 100 = 5.01, a jump).
    # market 2 is interleaved half a second later and moves by less than a factor of 1.5 at every step.
    ones = (100, 500, 2_505, 501, 100)
    twos = (1_000, 1_200, 1_100, 1_300, 1_250)
    fills = [fill(D1, k + 1, B + k * S, p, market=1, side=1 if k % 2 == 0 else -1) for k, p in enumerate(ones)]
    fills += [fill(D1, k + 11, B + k * S + 500_000, p, market=2, side=1) for k, p in enumerate(twos)]
    result = Scenario(tmp_path, fills).priced({})
    assert result.jumps is not None
    assert result.jumps.count == 2
    assert result.jumps.by_market_day == ((1, "2025-01-20", 2),)


def test_a_jump_across_the_boundary_of_two_windows_is_counted_once_on_the_day_of_the_later_print(
    tmp_path: Path,
) -> None:
    # the window of D1 settles its prints below D2 18:00. The print at D2 17:00 (price 100) is settled there, the print
    # at D2 19:00 (price 600, ratio 6) is settled by the window of D2 and is compared with the earlier one.
    fills = [
        fill(D1, 1, micros(D1, 12), 1_000, market=2, side=1),
        fill(D2, 2, micros(D2, 17), 100, market=1, side=1),
        fill(D2, 3, micros(D2, 19), 600, market=1, side=-1),
        fill(D3, 4, micros(D3, 12), 1_000, market=2, side=1),
    ]
    result = Scenario(tmp_path, fills).priced({})
    assert result.jumps is not None
    assert result.jumps.count == 1
    assert result.jumps.by_market_day == ((1, "2025-01-21", 1),)


def test_a_jump_between_two_prints_of_different_files_is_found_in_the_order_of_their_clocks(tmp_path: Path) -> None:
    # by clock: id 3 (file D1) at D1 23:59:45 (price 100), id 1 (file D2) at D1 23:59:50 (price 100), id 2 (file D1) at
    # D2 00:00:05 (price 700). Only the step id 1 to id 2 has a ratio above 5, so one jump on the day of id 2: D2.
    # In the order of (file, x) the file D1 would come first (id 3 at 100, id 2 at 700, then id 1 at 100) and the pass
    # would count TWO jumps (700 / 100 twice), so this fixture fails on a file order.
    # The six-hour clock guard: id 1 is 10 s before the block time of its file (the start of D2), id 2 is 5 s after
    # the block time of its file (the end of D1 is the latest block time), id 3 is in its own day.
    fills = [
        fill(D2, 1, micros(D1, 23, 59, 50), 100, market=1, side=1),
        fill(D1, 2, micros(D2, 0, 0, 5), 700, market=1, side=-1),
        fill(D1, 3, micros(D1, 23, 59, 45), 100, market=1, side=1),
    ]
    scenario = Scenario(tmp_path, fills)
    assert scenario.days == [D1, D2]
    result = scenario.priced({})
    assert result.jumps is not None
    assert result.jumps.count == 1
    assert result.jumps.by_market_day == ((1, "2025-01-21", 1),)


def test_a_print_joins_only_to_a_row_of_its_own_file(tmp_path: Path) -> None:
    # id 2 is a print of the file D2. D1's source returns its row, D2's source does not. The pass must stop on the
    # print with no row (count 1) even though the row exists in another file's source.
    fills = [
        fill(D1, 1, micros(D1, 12), 10_000, market=1, side=1),
        fill(D2, 2, micros(D2, 12), 10_010, market=1, side=-1),
    ]
    scenario = Scenario(tmp_path, fills)

    def source(day: object) -> accumulate.FilePrices:
        rows = [(m, i, v) for (m, i), v in sorted(scenario.prices[day].items())]  # type: ignore[index]
        if day == D1:
            rows.append((1, 2, 10_010))
        if day == D2:
            rows = [r for r in rows if r[1] != 2]
        return file_prices(rows)

    with pytest.raises(accumulate.DataError) as info:
        scenario.priced({}, source)  # type: ignore[arg-type]
    assert_stop(info, "1 print(s) with no row")


def test_prices_that_move_less_than_the_factor_give_no_jump(tmp_path: Path) -> None:
    fills = [fill(D1, k + 1, B + k * S, 1_000 + 300 * k, market=1, side=1 if k % 2 == 0 else -1) for k in range(5)]
    result = Scenario(tmp_path, fills).priced({})
    assert result.jumps is not None
    assert (result.jumps.count, result.jumps.by_market_day) == (0, ())


# ---------------------------------------------------------------- the refusals


def small(tmp_path: Path, **override: object) -> Scenario:
    return Scenario(tmp_path, [fill(D1, 1, B, 10_000, maker_fee=FEE_Z)], **override)


def test_a_list_of_eligible_market_weeks_without_a_source_is_refused(tmp_path: Path) -> None:
    scenario = small(tmp_path)
    with pytest.raises(ValueError, match="needs a price source"):
        accumulate.run_pass(scenario.root, scenario.types, scenario.days, scenario.config, eligible={})


def test_a_source_without_the_list_of_eligible_market_weeks_is_refused(tmp_path: Path) -> None:
    scenario = small(tmp_path)
    with pytest.raises(ValueError, match="needs the list of eligible"):
        accumulate.run_pass(scenario.root, scenario.types, scenario.days, scenario.config, source=Book(scenario.prices))


def test_a_priced_pass_of_the_scope_other_is_refused(tmp_path: Path) -> None:
    scenario = small(tmp_path, market_scope="other")
    with pytest.raises(ValueError, match="needs market_scope perp"):
        scenario.priced({})


@pytest.mark.parametrize("bad", [0.0, -1.0, math.nan, math.inf, -math.inf, "x", None])
def test_an_eligible_value_that_is_not_a_finite_number_above_zero_is_refused(tmp_path: Path, bad: object) -> None:
    scenario = small(tmp_path)
    with pytest.raises(ValueError, match="eligible holds a value"):
        scenario.priced({(1, W1): bad})  # type: ignore[dict-item]


def test_an_eligible_week_that_is_not_a_monday_is_refused(tmp_path: Path) -> None:
    scenario = small(tmp_path)
    with pytest.raises(ValueError, match="Monday"):
        scenario.priced({(1, W1 + 1): 1.0})


@pytest.mark.parametrize("bad", [5, (1,), (1, 2, 3), (1, "w"), ("m", W1), (1, 2.5)])
def test_an_eligible_key_that_is_not_a_pair_of_integers_is_refused(tmp_path: Path, bad: object) -> None:
    scenario = small(tmp_path)
    with pytest.raises(ValueError, match="pairs of integers"):
        scenario.priced({bad: 1.0})  # type: ignore[dict-item]


def test_numpy_integers_are_accepted_in_an_eligible_key(tmp_path: Path) -> None:
    result = small(tmp_path).priced({(np.int64(1), np.int64(W1)): 1.0})
    assert result.sums is not None
    assert result.sums["M"].market.tolist() == [1]


def _arrays(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "market": np.zeros(2, dtype=np.int64),
        "id": np.arange(2, dtype=np.int64),
        "value": np.ones(2, dtype=np.float64),
        "value_null": np.zeros(2, dtype=np.bool_),
        "amount": np.zeros(2, dtype=np.float64),
        "amount_null": np.zeros(2, dtype=np.bool_),
    }
    base.update(over)
    return base


def test_file_prices_takes_arrays_of_one_length_and_the_declared_types() -> None:
    assert len(accumulate.FilePrices(**_arrays())) == 2  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "over, text",
    [
        ({"value": np.ones(3, dtype=np.float64)}, "differs in length"),
        ({"value": np.ones(2, dtype=np.float32)}, "declared type"),
        ({"id": np.arange(2, dtype=np.int32)}, "declared type"),
        ({"value": np.ones((2, 1), dtype=np.float64)}, "declared type"),
        ({"value": [1.0, 2.0]}, "declared type"),
        ({"value_null": np.zeros(2, dtype=np.int8)}, "declared type"),
    ],
)
def test_file_prices_refuses_a_wrong_shape_or_type(over: dict[str, object], text: str) -> None:
    with pytest.raises(ValueError, match=text):
        accumulate.FilePrices(**_arrays(**over))  # type: ignore[arg-type]


def test_a_source_that_does_not_return_file_prices_is_refused(tmp_path: Path) -> None:
    scenario = small(tmp_path)
    with pytest.raises(ValueError, match="must return a FilePrices"):
        scenario.priced({}, lambda day: None)  # type: ignore[arg-type,return-value]


def test_an_error_of_the_source_passes_through_the_pass(tmp_path: Path) -> None:
    scenario = small(tmp_path)

    def source(day: object) -> accumulate.FilePrices:
        raise RuntimeError("source down")

    with pytest.raises(RuntimeError, match="source down"):
        scenario.priced({}, source)  # type: ignore[arg-type]
