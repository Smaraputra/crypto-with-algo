"""Tests of the generator of Part C (`dryrun.Generator`, `dryrun.advance_latent`, `dryrun.PlantSpec`), tests 1 to 9 of
the brief. Every archive is a hand-made one of four day files (2025-01-19 to 2025-01-22), the expected prices are
rebuilt in the test by `reference_prices` (support module), which draws one number at a time."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import numpy as np
import pytest

from horizon.zf1 import dryrun, lock, skeleton
from horizon.zf1.data import DataError
from tests.test_horizon_zf1_a1_skeleton_support import TYPES, make_config, micros, pr, write_files
from tests.test_horizon_zf1_a1b_support import D0, D1, D2, D3, FEE_Z, fill
from tests.test_horizon_zf1_c_support import (
    HAND_DAYS,
    HAND_WEEK,
    reference_prices,
    run_hand,
    write_hand,
)

SEED = 3


def basic_fills() -> list:
    """Six prints of market 1 on 2025-01-20 and four of market 2 on 2025-01-21, none of class Z."""
    out = [fill(D1, 1 + i, micros(D1, 10, 0, i * 7), None, market=1, side=1 if i % 2 == 0 else -1) for i in range(6)]
    out += [
        fill(D2, 11 + i, micros(D2, 9, 0, i * 5 + 1), None, market=2, side=-1 if i % 2 == 0 else 1) for i in range(4)
    ]
    return out


# ---------------------------------------------------------------- 1, 2, 3: the draws


def test_the_same_seed_gives_the_same_bytes_and_another_seed_other_prices(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_hand(root, basic_fills())
    one = run_hand(root, tmp_path, seed=1)
    two = run_hand(root, tmp_path, seed=1)
    other = run_hand(root, tmp_path, seed=2)
    assert [(day, values.tobytes()) for day, _rows, values in one.files] == [
        (day, values.tobytes()) for day, _rows, values in two.files
    ]
    assert one.generator.hexdigest() == two.generator.hexdigest()
    assert one.prices() == two.prices()
    assert other.generator.hexdigest() != one.generator.hexdigest()
    assert other.prices() != one.prices()


def test_the_first_three_prices_of_a_market_are_rebuilt_by_hand(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    x0 = micros(D1, 12)
    write_hand(
        root,
        [
            fill(D1, 1, x0, None, market=1, side=1),
            fill(D1, 2, x0 + 1_000_000, None, market=1, side=-1),
            fill(D1, 3, x0 + 4_000_000, None, market=1, side=1),
        ],
    )
    result = run_hand(root, tmp_path, seed=5, setting="W")
    # market 1: factor 1 + 1 % 4 = 2, so VOL_k = 3.0 x 2 and HALF_k = 2.5 x 2
    assert lock.DRY_MARKET_MOD == 4 and lock.DRY_SETTINGS["W"] == (3.0, 2.5)
    vol, half = 6.0, 5.0
    z = np.random.default_rng([5, 1]).standard_normal(2)
    latent_1 = 0.0 + vol * np.sqrt(1_000_000 / 1_000_000) * z[0]
    latent_2 = latent_1 + vol * np.sqrt(3_000_000 / 1_000_000) * z[1]
    expected = np.rint(
        lock.DRY_PRICE_SCALE
        * np.exp((np.array([0.0, latent_1, latent_2]) + 0.0 + np.array([1.0, -1.0, 1.0]) * half) / 10_000)
    )
    assert [result.prices()[(1, i)] for i in (1, 2, 3)] == expected.tolist()
    assert expected.tolist() == reference_prices(5, "W", 1, [x0, x0 + 1_000_000, x0 + 4_000_000], [1, -1, 1]).tolist()


def test_an_equal_x_makes_no_draw_and_the_next_draw_comes_at_the_third_print(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    x0 = micros(D1, 12)
    write_hand(
        root,
        [
            fill(D1, 1, x0, None, market=1, side=1),
            fill(D1, 2, x0, None, market=1, side=-1),
            fill(D1, 3, x0 + 1_000_000, None, market=1, side=1),
        ],
    )
    result = run_hand(root, tmp_path, seed=SEED)
    vol, half = 2.0, 0.6  # VOL = 1.0 and HALF = 0.3 of setting N, times the factor 2 of market 1
    z = float(np.random.default_rng([SEED, 1]).standard_normal(1)[0])
    latent = [0.0, 0.0, 0.0 + 0.0 + vol * np.sqrt(1_000_000 / 1_000_000) * z]
    expected = np.rint(
        lock.DRY_PRICE_SCALE * np.exp((np.array(latent) + 0.0 + np.array([1.0, -1.0, 1.0]) * half) / 10_000)
    )
    assert [result.prices()[(1, i)] for i in (1, 2, 3)] == expected.tolist()
    # the second print has the first print's L (0.0) and only its side differs
    assert result.prices()[(1, 1)] != result.prices()[(1, 2)]


# ---------------------------------------------------------------- 4: the walk across midnight


def test_prints_with_crossed_x_are_priced_once_in_the_global_order_of_their_market(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    fills = [
        # market 1: file D1 holds two prints whose clocks are after midnight, file D2 holds two that are earlier
        fill(D1, 14, micros(D1, 23), None, market=1, side=1),
        fill(D1, 11, micros(D2, 0, 0, 2), None, market=1, side=1),
        fill(D2, 12, micros(D2, 0, 0, 1), None, market=1, side=-1),
        fill(D2, 13, micros(D2, 0, 0, 2), None, market=1, side=-1),
        # file D2 also holds a clock before its own midnight (gate 188 finding 4)
        fill(D2, 15, micros(D1, 23, 30), None, market=1, side=1),
        fill(D1, 21, micros(D1, 23, 59, 59, 500_000), None, market=2, side=-1),
        fill(D2, 22, micros(D2, 0, 0, 0, 100_000), None, market=2, side=1),
    ]
    write_hand(root, fills)
    result = run_hand(root, tmp_path, seed=SEED)
    prices = result.prices()
    assert len(prices) == 7  # every print once (`prices` refuses a repeat)
    x1 = [micros(D1, 23), micros(D1, 23, 30), micros(D2, 0, 0, 1), micros(D2, 0, 0, 2), micros(D2, 0, 0, 2)]
    one = reference_prices(SEED, "N", 1, x1, [1, 1, -1, 1, -1])
    assert [prices[(1, i)] for i in (14, 15, 12, 11, 13)] == one.tolist()
    x2 = [micros(D1, 23, 59, 59, 500_000), micros(D2, 0, 0, 0, 100_000)]
    two = reference_prices(SEED, "N", 2, x2, [-1, 1])
    assert [prices[(2, i)] for i in (21, 22)] == two.tolist()
    by_day = {day: rows.id.tolist() for day, rows, _values in result.files}
    # each file is in its own `(market, x, id)` order
    assert by_day == {D0: [], D1: [14, 11, 21], D2: [15, 12, 13, 22], D3: []}


# ---------------------------------------------------------------- 5: batching


def test_one_batch_and_three_batches_give_the_same_bits_of_the_latent_value() -> None:
    x = np.array([10, 10, 1_000_010, 1_000_010, 4_000_010, 9_000_010, 9_000_011], dtype=np.int64)
    whole = dryrun.advance_latent(np.random.default_rng([1, 1]), 2.0, x, None, None)
    rng = np.random.default_rng([1, 1])
    parts = []
    last_x: int | None = None
    last_l: float | None = None
    for cut in (slice(0, 3), slice(3, 4), slice(4, 7)):
        chunk = dryrun.advance_latent(rng, 2.0, x[cut], last_x, last_l)
        parts.append(chunk)
        last_x, last_l = int(x[cut][-1]), float(chunk[-1])
    assert np.concatenate(parts).tobytes() == whole.tobytes()
    # no draw for the first print and for an equal x: four draws for four positive steps
    z = np.random.default_rng([1, 1]).standard_normal(4)
    assert whole[:2].tolist() == [0.0, 0.0]
    assert whole[2] == 0.0 + 2.0 * np.sqrt(1_000_000 / 1_000_000) * z[0]
    assert whole[3] == whole[2]
    assert whole[4] == whole[3] + 2.0 * np.sqrt(3_000_000 / 1_000_000) * z[1]
    assert whole[5] == whole[4] + 2.0 * np.sqrt(5_000_000 / 1_000_000) * z[2]
    assert whole[6] == whole[5] + 2.0 * np.sqrt(1 / 1_000_000) * z[3]


def test_x_that_is_not_in_clock_order_raises() -> None:
    with pytest.raises(DataError, match="not in clock order"):
        dryrun.advance_latent(np.random.default_rng([1, 1]), 1.0, np.array([5, 4], dtype=np.int64), None, None)
    with pytest.raises(DataError, match="not in clock order"):
        dryrun.advance_latent(np.random.default_rng([1, 1]), 1.0, np.array([5], dtype=np.int64), 9, 0.0)


# ---------------------------------------------------------------- 6: plants


def maker_plant_fills() -> tuple[list, int]:
    x_j = micros(D1, 12)
    return [
        fill(D1, 100, x_j, None, market=1, side=1, maker_fee=FEE_Z),
        fill(D1, 101, x_j + 50_000, None, market=1, side=-1),
        fill(D1, 102, x_j + 100_000, None, market=1, side=1),
        fill(D1, 103, x_j + 200_000, None, market=1, side=-1),
        fill(D1, 104, micros(D1, 13), None, market=1, side=1),
    ], x_j


def unit_side(result, key: str, x: int) -> int:
    for window in result.units:
        xs = window[f"{key}_x"].tolist()
        if x in xs:
            return int(window[f"{key}_side"][xs.index(x)])
    raise AssertionError("the unit was not seen")


def test_a_maker_plant_moves_the_prints_from_the_unit_plus_100_ms_on_by_its_shift(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    fills, x_j = maker_plant_fills()
    write_hand(root, fills)
    plain = run_hand(root, tmp_path, seed=SEED)
    spec = dryrun.PlantSpec("M", {(1, HAND_WEEK): 2.0}, 1.0)
    planted = run_hand(root, tmp_path, seed=SEED, plants=spec)
    side = unit_side(planted, "m", x_j)
    assert side in (1, -1)
    shift = side * lock.PLANT_SIZE * 2.0 / 1.0
    xs = [x_j, x_j + 50_000, x_j + 100_000, x_j + 200_000, micros(D1, 13)]
    signs = [1, -1, 1, -1, 1]
    offsets = [0.0, 0.0, shift, shift, shift]
    expected = reference_prices(SEED, "N", 1, xs, signs, offsets).tolist()
    assert [planted.prices()[(1, i)] for i in range(100, 105)] == expected
    # the draws are those of the unplanted pass: the prints before the start are equal bit for bit, the others differ
    assert [planted.prices()[(1, i)] for i in (100, 101)] == [plain.prices()[(1, i)] for i in (100, 101)]
    for i in (102, 103, 104):
        assert planted.prices()[(1, i)] != plain.prices()[(1, i)]
    assert lock.PLANT_M_DELAY_US == 100_000


def test_a_taker_plant_moves_the_prints_from_the_event_minus_150_ms_on_by_its_shift(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    x_e = micros(D1, 12)
    fills = [
        fill(D1, 200, x_e - 200_000, None, market=1, side=1),
        fill(D1, 201, x_e - 150_000, None, market=1, side=-1),
        fill(D1, 202, x_e - 100_000, None, market=1, side=1),
        fill(D1, 203, x_e, None, market=1, side=-1, taker_fee=FEE_Z),
        fill(D1, 204, x_e + 1_000_000, None, market=1, side=1),
    ]
    write_hand(root, fills)
    plain = run_hand(root, tmp_path, seed=SEED)
    spec = dryrun.PlantSpec("T", {(1, HAND_WEEK): 2.0}, 1.0)
    planted = run_hand(root, tmp_path, seed=SEED, plants=spec)
    side = unit_side(planted, "t", x_e)
    shift = side * lock.PLANT_SIZE * 2.0 / 1.0
    xs = [x_e - 200_000, x_e - 150_000, x_e - 100_000, x_e, x_e + 1_000_000]
    expected = reference_prices(SEED, "N", 1, xs, [1, -1, 1, -1, 1], [0.0, shift, shift, shift, shift]).tolist()
    assert [planted.prices()[(1, i)] for i in range(200, 205)] == expected
    assert planted.prices()[(1, 200)] == plain.prices()[(1, 200)]
    for i in range(201, 205):
        assert planted.prices()[(1, i)] != plain.prices()[(1, i)]
    assert lock.PLANT_T_LEAD_US == 150_000


def test_a_plant_on_an_unjudged_unit_or_a_market_week_with_no_spread_moves_nothing(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    # a unit of class Z in the reference-only file of 2025-01-19 is not judged
    unjudged = [
        fill(D0, 300, micros(D0, 12), None, market=1, side=1, maker_fee=FEE_Z, taker_fee=FEE_Z),
        fill(D0, 301, micros(D0, 12, 0, 1), None, market=1, side=-1),
        fill(D1, 302, micros(D1, 12), None, market=1, side=1),
    ]
    write_hand(root, unjudged)
    plain = run_hand(root, tmp_path, seed=SEED)
    for leg in ("M", "T"):
        planted = run_hand(root, tmp_path, seed=SEED, plants=dryrun.PlantSpec(leg, {(1, HAND_WEEK): 2.0}, 1.0))
        assert [(d, v.tobytes()) for d, _r, v in planted.files] == [(d, v.tobytes()) for d, _r, v in plain.files]
    # a judged unit of class Z whose market-week has no measured spread in the spec
    fills, _x = maker_plant_fills()
    again = tmp_path / "second"
    write_hand(again, fills)
    plain = run_hand(again, tmp_path, seed=SEED)
    for table in ({}, {(2, HAND_WEEK): 2.0}, {(1, HAND_WEEK + 7): 2.0}):
        planted = run_hand(again, tmp_path, seed=SEED, plants=dryrun.PlantSpec("M", table, 1.0))
        assert planted.prices() == plain.prices()


def test_the_plant_size_comes_from_the_unplanted_record_and_a_spec_refuses_a_bad_leg_or_s_ref() -> None:
    record = {
        "market_weeks": [
            {
                "market_id": 1,
                "week_start": "2025-01-20",
                "minutes": 700,
                "judged_week": True,
                "S_kv": 3.0,
                "S_star_kv": 2.0,
            },
            {
                "market_id": 2,
                "week_start": "2025-01-20",
                "minutes": 400,
                "judged_week": True,
                "S_kv": None,
                "S_star_kv": None,
            },
            {
                "market_id": 1,
                "week_start": "2025-01-27",
                "minutes": 900,
                "judged_week": False,
                "S_kv": 5.0,
                "S_star_kv": 4.0,
            },
        ]
    }
    assert dryrun.starred(record) == {(1, HAND_WEEK): 2.0, (1, HAND_WEEK + 7): 4.0}
    # the density reader's rule: a judged week with a spread, with its minutes
    assert dryrun.measured_minutes(record) == {(1, HAND_WEEK): 700}
    with pytest.raises(ValueError, match="leg M or leg T"):
        dryrun.PlantSpec("X", {}, 1.0)
    with pytest.raises(ValueError, match="s_ref above zero"):
        dryrun.PlantSpec("M", {}, 0.0)


# ---------------------------------------------------------------- 7: the files handed on


def test_the_sink_gets_every_file_once_in_day_order_an_empty_file_included(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_hand(root, basic_fills())
    result = run_hand(root, tmp_path, seed=SEED)
    assert [day for day, _rows, _values in result.files] == list(HAND_DAYS)
    sizes = {day: len(rows) for day, rows, _values in result.files}
    assert sizes == {D0: 0, D1: 6, D2: 4, D3: 0}
    for _day, rows, values in result.files:
        assert values.dtype == np.float64 and len(values) == len(rows)
        assert rows.market.dtype == np.int64 and rows.id.dtype == np.int64
        assert rows.block_ms.dtype == np.int64 and rows.side.dtype == np.int8


def test_a_file_that_was_not_handed_on_raises_at_finish(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_hand(root, basic_fills())
    generator = dryrun.Generator(SEED, "N", perp_ids=(1, 2), sink=lambda day, rows, values: None)
    with pytest.raises(DataError, match="not handed on"):
        generator.finish()  # no window at all
    seen: list[skeleton.Window] = []

    def visit(window: skeleton.Window) -> None:
        seen.append(window)
        if len(seen) < len(HAND_DAYS):
            generator(window)

    skeleton.walk(root, TYPES, list(HAND_DAYS), make_config(tmp_path), visit)
    with pytest.raises(DataError, match="not handed on"):
        generator.finish()


# ---------------------------------------------------------------- 8: the price guard


def test_a_price_at_or_below_zero_raises_and_the_smallest_price_is_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "archive"
    write_hand(root, basic_fills())
    ok = run_hand(root, tmp_path, seed=SEED)
    assert ok.generator.min_price == min(ok.prices().values())
    monkeypatch.setattr(lock, "DRY_PRICE_SCALE", 0)
    generator = dryrun.Generator(SEED, "N", perp_ids=(1, 2), sink=lambda day, rows, values: None)
    with pytest.raises(DataError, match="synthetic price at or below zero"):
        skeleton.walk(root, TYPES, list(HAND_DAYS), make_config(tmp_path), generator)
    assert generator.min_price == 0.0
    monkeypatch.setattr(lock, "DRY_PRICE_SCALE", float("inf"))
    generator = dryrun.Generator(SEED, "N", perp_ids=(1, 2), sink=lambda day, rows, values: None)
    with pytest.raises(DataError, match="synthetic price is not finite"):
        skeleton.walk(root, TYPES, list(HAND_DAYS), make_config(tmp_path), generator)


# ---------------------------------------------------------------- 9: the guards


def test_a_negative_market_id_raises_before_any_draw(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    spot = {day: [pr(day, 8_000_000 + i, micros(day, 12), market=3)] for i, day in enumerate((D0, D2, D3))}
    write_files(root, {**spot, D1: [pr(D1, 5, micros(D1, 12), market=-5)]})
    types = {**TYPES, -5: "perp"}
    generator = dryrun.Generator(SEED, "N", perp_ids=(1, 2, -5), sink=lambda day, rows, values: None)
    with pytest.raises(DataError, match="negative market id"):
        skeleton.walk(root, types, list(HAND_DAYS), make_config(tmp_path), generator)


def test_a_print_of_a_market_that_is_not_a_perp_market_of_the_pass_raises(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_hand(root, basic_fills())
    generator = dryrun.Generator(SEED, "N", perp_ids=(1,), sink=lambda day, rows, values: None)
    with pytest.raises(DataError, match="not a perp market of the pass"):
        skeleton.walk(root, TYPES, list(HAND_DAYS), make_config(tmp_path), generator)


def test_a_print_priced_outside_the_centre_day_and_the_day_before_raises(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    write_hand(root, basic_fills())
    generator = dryrun.Generator(SEED, "N", perp_ids=(1, 2), sink=lambda day, rows, values: None)

    def visit(window: skeleton.Window) -> None:
        prints = dataclasses.replace(window.prints, file_day=window.prints.file_day - 5)
        generator(dataclasses.replace(window, prints=prints))

    with pytest.raises(DataError, match="not its file's day or the day after it"):
        skeleton.walk(root, TYPES, list(HAND_DAYS), make_config(tmp_path), visit)


def test_a_plant_that_starts_before_the_settled_bound_of_the_earlier_windows_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "archive"
    fills, _x = maker_plant_fills()
    write_hand(root, fills)
    monkeypatch.setattr(lock, "PLANT_M_DELAY_US", -(10**15))
    spec = dryrun.PlantSpec("M", {(1, HAND_WEEK): 2.0}, 1.0)
    generator = dryrun.Generator(SEED, "N", perp_ids=(1, 2), plants=spec, sink=lambda day, rows, values: None)
    with pytest.raises(DataError, match="starts before the settled bound"):
        skeleton.walk(root, TYPES, list(HAND_DAYS), make_config(tmp_path), generator)


def test_a_setting_that_is_not_a_dry_run_setting_is_refused() -> None:
    with pytest.raises(ValueError, match="dry-run settings"):
        dryrun.Generator(1, "Q", perp_ids=(1,), sink=lambda day, rows, values: None)
