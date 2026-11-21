"""Tests for horizon.f1.describe: descriptive numbers for rule 8 of horizon-f1 lock."""

from __future__ import annotations

import ast
import datetime as dt
import json
import math
from pathlib import Path

import numpy as np
import pytest

from horizon.f1 import data, describe, features, grid, lock, store

DAY = lock.READ_FIRST_DATE + dt.timedelta(days=4)
D0 = data.day_start_ms(DAY)
N = grid.N_TICKS


def flat(bid=100.0, ask=100.02):
    """A full day of present rows with one book. Sampled 5 ms after each tick, frames 120 ms old."""
    t = D0 + 100 * np.arange(N, dtype=np.int64)
    return grid.VenueGrid(
        start_ms=D0,
        claimed=np.ones(N, bool),
        present=np.ones(N, bool),
        st=t + 5,
        exch=t - 120,
        recv=t - 10,
        bid=np.full(N, bid),
        ask=np.full(N, ask),
        bid_sz=np.full(N, 5.0),
        ask_sz=np.full(N, 5.0),
        rt100=np.full(N, 1.0),
        duplicates=0,
    )


def feats_for(usable):
    k = np.arange(lock.DAY_S, dtype=np.int64)
    return features.DayFeatures(
        day=DAY,
        x=np.zeros((lock.DAY_S, 25)),
        usable=usable,
        reason=np.where(usable, 0, 1).astype(np.int8),
        lighter_ok=usable,
        binance_ok=usable,
        st=np.where(usable, D0 + 1000 * k + 5, data.MISSING_TIME),
        spread=np.zeros(lock.DAY_S),
        y=np.zeros((lock.DAY_S, 6)),
    )


def no_prints():
    z = np.zeros(0)
    return data.PrintRows(
        t=z.astype(np.int64),
        recv=z.astype(np.int64),
        usd=z,
        buy=z.astype(bool),
        liq=z.astype(bool),
        trade=z.astype(bool),
        fee_class=z.astype(np.int8),
    )


def test_keys_and_json():
    notes, fee_moves = describe.coin_notes(
        DAY,
        flat(),
        flat(),
        no_prints(),
        feats_for(np.ones(lock.DAY_S, bool)),
    )
    assert set(notes) == {
        "usable",
        "reasons",
        "duplicates",
        "st_outside",
        "range_bps",
        "move10",
        "binance_age",
        "clock",
        "fee",
    }
    dumped = json.dumps(notes)
    assert isinstance(dumped, str)
    assert notes["usable"] == lock.DAY_S
    assert notes["reasons"] == [86_400, 0, 0, 0, 0, 0, 0]
    assert notes["duplicates"] == {"lighter": 0, "binance": 0}
    assert set(fee_moves) == {0, 1, 2}
    for fc in (0, 1, 2):
        assert len(fee_moves[fc]) == 0
        assert fee_moves[fc].dtype == np.float64


def test_range_and_move10():
    lighter = flat()
    lighter.bid[400_000:] *= 1.01
    lighter.ask[400_000:] *= 1.01

    usable = np.zeros(lock.DAY_S, bool)
    usable[:50_000] = True
    feats = feats_for(usable)

    notes, _ = describe.coin_notes(DAY, lighter, flat(), no_prints(), feats)
    assert notes["range_bps"] == pytest.approx(10_000 * math.log(1.01), rel=1e-12)

    move10 = notes["move10"]
    assert move10["usable"]["sum"] == pytest.approx(10 * 10_000 * math.log(1.01), rel=1e-9)
    assert move10["usable"]["n"] == 50_000
    assert move10["other"]["sum"] == pytest.approx(0.0, abs=1e-9)
    assert move10["other"]["n"] == lock.DAY_S - 50_000 - 10

    lighter.present[10] = False
    lighter.bid[10] = np.nan
    lighter.ask[10] = np.nan
    notes_missing_10, _ = describe.coin_notes(DAY, lighter, flat(), no_prints(), feats)
    assert notes_missing_10["move10"]["usable"]["n"] == 50_000 - 1

    empty_lighter = grid.empty_grid(D0, N)
    notes_empty, _ = describe.coin_notes(DAY, empty_lighter, flat(), no_prints(), feats)
    assert notes_empty["range_bps"] is None
    assert notes_empty["move10"]["usable"]["n"] == 0
    assert notes_empty["move10"]["other"]["n"] == 0


def test_st_outside():
    feats = feats_for(np.ones(lock.DAY_S, bool))
    feats.st[7] = D0 + 7_000 + 51
    feats.st[9] = D0 + 9_000 - 1
    feats.st[11] = D0 + 11_000 + 50
    notes, _ = describe.coin_notes(DAY, flat(), flat(), no_prints(), feats)
    assert notes["st_outside"] == 2


def test_binance_age_by_hour():
    binance = flat()
    binance.exch[slice(3 * 36_000, 4 * 36_000)] -= 2_000
    binance.exch[slice(5 * 36_000, 5 * 36_000 + 600)] = data.MISSING_TIME

    feats = feats_for(np.ones(lock.DAY_S, bool))
    notes, _ = describe.coin_notes(DAY, flat(), binance, no_prints(), feats)
    assert notes["binance_age"]["usable"] == [3_600] * 24

    expected_old = [0] * 24
    expected_old[3] = 3_600
    assert notes["binance_age"]["old"] == expected_old

    expected_no_exch = [0] * 24
    expected_no_exch[5] = 60
    assert notes["binance_age"]["no_exch"] == expected_no_exch

    usable_100 = np.zeros(lock.DAY_S, bool)
    usable_100[:100] = True
    feats_100 = feats_for(usable_100)
    notes_100, _ = describe.coin_notes(DAY, flat(), binance, no_prints(), feats_100)
    assert notes_100["binance_age"]["usable"][0] == 100
    assert sum(notes_100["binance_age"]["usable"]) == 100


def test_clock_groups():
    notes_flat, _ = describe.coin_notes(
        DAY,
        flat(),
        flat(),
        no_prints(),
        feats_for(np.ones(lock.DAY_S, bool)),
    )
    clock = notes_flat["clock"]
    assert clock["all"]["spread_n"] == 86_400
    assert clock["mark"]["spread_n"] == 288 * 11
    assert clock["rest"]["spread_n"] == 288 * 31
    assert clock["h21"]["spread_n"] == 3_600
    assert clock["not_h21"]["spread_n"] == 82_800
    assert clock["all"]["spread_sum"] == pytest.approx(86_400 * 10_000 * 0.02 / 100.01, rel=1e-9)
    assert clock["all"]["move_n"] == 86_400
    assert clock["all"]["move_sum"] == pytest.approx(0.0, abs=1e-9)

    lighter_step = flat()
    lighter_step.bid[3:] *= 1.001
    lighter_step.ask[3:] *= 1.001
    notes_step, _ = describe.coin_notes(
        DAY,
        lighter_step,
        flat(),
        no_prints(),
        feats_for(np.ones(lock.DAY_S, bool)),
    )
    assert notes_step["clock"]["mark"]["move_sum"] == pytest.approx(10_000 * math.log(1.001), rel=1e-9)
    assert notes_step["clock"]["rest"]["move_sum"] == pytest.approx(0.0, abs=1e-9)

    lighter_step.present[4] = False
    lighter_step.bid[4] = np.nan
    lighter_step.ask[4] = np.nan
    notes_no4, _ = describe.coin_notes(
        DAY,
        lighter_step,
        flat(),
        no_prints(),
        feats_for(np.ones(lock.DAY_S, bool)),
    )
    assert notes_no4["clock"]["all"]["move_n"] == 86_399
    assert notes_no4["clock"]["mark"]["move_sum"] == pytest.approx(0.0, abs=1e-9)


def test_fee_class_moves():
    lighter = flat()
    lighter.bid[1_000:] *= 1.002
    lighter.ask[1_000:] *= 1.002
    lighter.present[2_998:3_001] = False
    lighter.bid[2_998:3_001] = np.nan
    lighter.ask[2_998:3_001] = np.nan

    recv_list = [
        D0 + 100_250,
        D0 + 100_250,
        D0 + 200_000,
        D0 + 500,
        D0 + lock.DAY_MS + 5,
        D0 + 300_000,
        D0 + 100_250,
    ]
    prints = data.PrintRows(
        t=np.array(recv_list, dtype=np.int64),
        recv=np.array(recv_list, dtype=np.int64),
        usd=np.full(len(recv_list), 100.0),
        buy=np.array([True, False, True, True, True, True, True], dtype=bool),
        liq=np.array([False, False, False, False, False, False, True], dtype=bool),
        trade=np.array([True, True, True, True, True, True, False], dtype=bool),
        fee_class=np.array([0, 2, 1, 0, 0, 0, 0], dtype=np.int8),
    )
    notes, fee_moves = describe.coin_notes(
        DAY,
        lighter,
        flat(),
        prints,
        feats_for(np.ones(lock.DAY_S, bool)),
    )
    assert notes["fee"] == {"used": [1, 1, 1], "outside": 2, "no_state": 1}
    assert fee_moves[0].tolist() == pytest.approx([10_000 * math.log(1.002)])
    assert fee_moves[2].tolist() == pytest.approx([-10_000 * math.log(1.002)])
    assert fee_moves[1].tolist() == pytest.approx([0.0], abs=1e-12)


def test_a_fall_counts_as_a_move_of_its_size():
    lit = flat()
    lit.bid[400_000:] *= 0.99
    lit.ask[400_000:] *= 0.99
    notes, _ = describe.coin_notes(DAY, lit, flat(), no_prints(), feats_for(np.ones(lock.DAY_S, bool)))
    assert notes["move10"]["usable"]["sum"] == pytest.approx(10 * 10_000 * abs(math.log(0.99)), rel=1e-9)
    assert notes["range_bps"] == pytest.approx(10_000 * abs(math.log(0.99)), rel=1e-12)


def test_the_hour_from_21_to_22_is_its_own_group():
    lit = flat()
    first = 21 * 36_000  # the first tick of 21:00 UTC
    lit.ask[first : first + 36_000] += 0.02  # a wider book for that hour only
    lit.bid[first + 3 :] *= 1.001  # and a move inside its first 400 ms
    lit.ask[first + 3 :] *= 1.001
    notes, _ = describe.coin_notes(DAY, lit, flat(), no_prints(), feats_for(np.ones(lock.DAY_S, bool)))
    clock = notes["clock"]
    assert clock["h21"]["spread_n"] == 3_600 and clock["not_h21"]["spread_n"] == 82_800
    assert clock["h21"]["spread_sum"] / 3_600 > 1.9 * clock["not_h21"]["spread_sum"] / 82_800
    assert clock["h21"]["move_sum"] == pytest.approx(10_000 * math.log(1.001), rel=1e-6)
    assert clock["not_h21"]["move_sum"] == pytest.approx(0.0, abs=1e-9)
    assert clock["all"]["move_sum"] == pytest.approx(clock["h21"]["move_sum"], rel=1e-12)


def test_the_fee_move_ends_at_the_largest_tick_at_or_below_recv():
    lit = flat()
    lit.bid[1_000:] *= 1.002
    lit.ask[1_000:] *= 1.002
    # received 50 ms before the tick of the step: the last tick at or below recv is 999, still the old price
    prints = data.PrintRows(
        t=np.array([D0 + 99_000], dtype=np.int64),
        recv=np.array([D0 + 99_950], dtype=np.int64),
        usd=np.array([100.0]),
        buy=np.array([True]),
        liq=np.array([False]),
        trade=np.array([True]),
        fee_class=np.array([1], dtype=np.int8),
    )
    notes, moves = describe.coin_notes(DAY, lit, flat(), prints, feats_for(np.ones(lock.DAY_S, bool)))
    assert notes["fee"] == {"used": [0, 1, 0], "outside": 0, "no_state": 0}
    assert moves[1].tolist() == pytest.approx([0.0], abs=1e-12)


def test_day_notes_covers_every_coin():
    grids = store.DayGrids(
        day=DAY,
        lighter={c: flat() for c in lock.COINS},
        binance={c: flat() for c in lock.COINS},
        prints={c: no_prints() for c in lock.COINS},
    )
    feats = {c: feats_for(np.ones(lock.DAY_S, bool)) for c in lock.COINS}
    notes, moves = describe.day_notes(grids, feats)
    assert set(notes) == set(lock.COINS) == set(moves)
    expected_eth_notes, _ = describe.coin_notes(DAY, flat(), flat(), no_prints(), feats["ETH"])
    assert notes["ETH"] == expected_eth_notes


def test_imports_stay_inside_the_package():
    tree = ast.parse(Path(describe.__file__).read_text(encoding="utf-8"))
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            seen.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            if node.module == "horizon.f1":
                assert {alias.name for alias in node.names} <= {"data", "features", "grid", "lock", "store"}
            else:
                seen.add(node.module)
    assert seen <= {"__future__", "collections.abc", "datetime", "math", "numpy", "typing"}, seen
