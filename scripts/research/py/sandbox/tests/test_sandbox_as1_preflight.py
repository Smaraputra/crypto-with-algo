"""Tests for sandbox.as1_preflight (build brief 62e2, draft 5): the return-free preflight of study AS1.

Every file, frame and array here is synthetic and lives in memory or under `tmp_path`. No real pull, no network and no
file dated 2025-01-01 or later is read, and no test asserts any count or value of the real data. The test seeds are the
literals of `SEEDS` (test 28), none of them reserved, and every generator of this file takes a name that comes from
them. Each test name carries its number of the test table of the brief (`test_NN_...`). The hand derivations in the
tests are plain arithmetic on the rows of a panel that starts on 2024-01-01 (row 0).
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import inspect
import json
import math
import re
import zipfile
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
import test_sandbox_as1_declaration as dt
import test_sandbox_as1_features as ft

from sandbox import as1_declaration as decl
from sandbox import as1_features as feat
from sandbox import as1_preflight as pre
from sandbox import book, x1_preflight
from sandbox.x1_universe import REQUIRED_COINS, ReaderError, UniverseError, iso_day

SEEDS = (49151, 49152, 49153, 49154, 49155, 49156, 49157, 49158)
SEED_CLEAN, SEED_LATE, SEED_DEFECT, SEED_BLOCK, SEED_ONE, SEED_PRICE, SEED_LOOP, SEED_CMD = SEEDS
ALL = decl.SIGNALS
PAIRS = [(signal, L) for signal in decl.SIGNALS for L in decl.LOOKBACKS_BY_SIGNAL[signal]]
WMASK = {signal: ("2024-02", ("2024-01",)) for signal in decl.SIGNALS}
SOURCE = Path(pre.__file__)
THIS_FILE = Path(__file__)
UNIVERSE_KEYS = ("30", "50", "100")
CANDIDATE_KEYS = ("H1-d0", "H1-d1", "H7-d0", "H7-d1", "H28-d0", "H28-d1")
NOTE = (
    "firstDayWith10Fresh counts coins with a fresh score only. firstDayWith10Candidates counts coins that also have "
    "the three stale scores of the line, whose lags depend on the hold and the delay, under the rule of the engine. "
    "Both name a decision day, and the engine fills at the open of the next day at delay 0 and of the day after that "
    "at delay 1. A cell's own start is recorded by the study run and is not in this file."
)


# Helpers: worlds


def W3(first: str) -> dict[str, tuple[str, tuple[str, ...]]]:
    """The windows of the three signals with the given first month and no masked month."""
    return {signal: (first, ()) for signal in decl.SIGNALS}


def day_of(row: int) -> str:
    """The ISO name of row `row` of a panel that starts on 2024-01-01."""
    return iso_day(ft.D0_2024 + row * ft.DAY)


def clean_market(n_coins: int, n_days: int) -> feat.ActivityMarket:
    """Every bar usable for every signal, distinct volumes by coin."""
    return ft.market_of(ft.make_frames(SEED_CLEAN, n_coins, n_days, ft.D0_2024))


def result_of(market: feat.ActivityMarket, windows: Any, kept: Any = ALL) -> dict[str, Any]:
    return pre.preflight_as1(market, windows, kept)["as1"]


def universe_keys(H: int) -> tuple[str, ...]:
    """The universes of a hold: U = 100 with H = 1 does not exist."""
    return tuple(str(U) for U in decl.UNIVERSES if not (U == decl.EXCLUDED_UNIVERSE and H == decl.EXCLUDED_HOLD))


def candidates_expected(row: int, last_row: int, H: int) -> dict[str, str | None]:
    """The entry of one hold and delay when the first candidate row is `row` and the panel ends at `last_row`."""
    day = day_of(row) if row <= last_row else None
    return dict.fromkeys(universe_keys(H), day)


def all_keys(node: Any) -> list[str]:
    keys: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            keys.append(key)
            keys.extend(all_keys(value))
    elif isinstance(node, list):
        for item in node:
            keys.extend(all_keys(item))
    return keys


def all_leaves(node: Any) -> Iterator[Any]:
    if isinstance(node, dict):
        for key, value in node.items():
            assert isinstance(key, str)
            yield from all_leaves(value)
    elif isinstance(node, list):
        for item in node:
            yield from all_leaves(item)
    else:
        yield node


def with_extra_day(market: feat.ActivityMarket) -> feat.ActivityMarket:
    """The market with one more panel row, empty, one day after the last day."""
    panel = market.panel
    extra = np.full((1, len(panel.symbols)), np.nan)
    fields = {name: np.vstack([getattr(panel, name), extra]) for name in ft.FIELDS}
    days = np.append(panel.days, panel.days[-1] + ft.DAY)
    longer = book.Panel(days=days, symbols=panel.symbols, **fields)
    universe = dataclasses.replace(market.universe, panel=longer)
    return feat.ActivityMarket(universe, np.vstack([market.trades, extra]))


def edge_market(seed: int, n_coins: int = 12) -> feat.ActivityMarket:
    """92 days from 2024-10-01: the last day is 2024-12-31, which ends exactly at the end of exploration."""
    frames = ft.make_frames(seed, n_coins, 92, ft.D0_2024 + 274 * ft.DAY)
    return ft.market_of(frames)


def defect_frames() -> dict[str, pd.DataFrame]:
    """Test 3: defects of every class on the first two coins."""
    names = ft.symbol_names(12)
    frames = ft.make_frames(SEED_DEFECT, 12, 91, ft.D0_2024)
    ft.edit(frames, names[0], 40, quoteVolume=0.0)
    ft.edit(frames, names[0], 41, trades=math.nan)
    ft.edit(frames, names[0], 42, trades=-1.0)
    ft.edit(frames, names[0], 43, trades=0.0)
    ft.edit(frames, names[0], 44, trades=math.inf)
    ft.edit(frames, names[0], 45, volume=0.0, quoteVolume=0.0, trades=0.0)
    ft.edit(frames, names[1], 3, trades=0.0)
    ft.edit(frames, names[1], 4, quoteVolume=0.0)
    return frames


def blocked_frames(*, defect: bool) -> dict[str, pd.DataFrame]:
    """Test 5: four coins touched on day 70 (a defect, a defect, a missing bar, a book bar that is no bar here)."""
    names = ft.symbol_names(12)
    frames = ft.make_frames(SEED_BLOCK, 12, 100, ft.D0_2024)
    if defect:
        ft.edit(frames, names[0], 70, quoteVolume=0.0)
        ft.edit(frames, names[1], 70, trades=0.0)
        ft.edit(frames, names[3], 70, volume=0.0, quoteVolume=0.0, trades=0.0)
        frames[names[2]] = frames[names[2]].drop(index=70).reset_index(drop=True)
    return frames


def late_market(*, nine: bool) -> feat.ActivityMarket:
    """Test 8: ten coins, the tenth starts on 2024-02-15 (row 45). With `nine` the tenth coin is left out."""
    names = ft.symbol_names(10)
    frames = ft.make_frames(SEED_LATE, 10, 200, ft.D0_2024)
    if nine:
        del frames[names[9]]
    else:
        frames[names[9]] = frames[names[9]].iloc[45:].reset_index(drop=True)
    return ft.market_of(frames)


def messy_market() -> feat.ActivityMarket:
    """Test 11: missing bars, bad quote volumes and trade counts, late coins, three coins with no usable trades."""
    names = ft.symbol_names(14)
    frames = ft.make_frames(SEED_LOOP, 14, 230, ft.D0_2024)
    for name in names[10:13]:
        for row in (40, 100, 140, 180, 220):
            ft.edit(frames, name, row, trades=math.nan)
    ft.edit(frames, names[0], 200, quoteVolume=0.0)
    ft.edit(frames, names[1], 200, quoteVolume=0.0)
    ft.edit(frames, names[4], 150, quoteVolume=0.0)
    ft.edit(frames, names[6], 120, trades=-1.0)
    ft.edit(frames, names[3], 90, trades=0.0)
    frames[names[2]] = frames[names[2]].drop(index=[60, 61, 62]).reset_index(drop=True)
    frames[names[5]] = frames[names[5]].iloc[100:].reset_index(drop=True)
    frames[names[13]] = frames[names[13]].iloc[30:].reset_index(drop=True)
    return ft.market_of(frames)


def damage(panel: book.Panel, trades: np.ndarray) -> tuple[dict[str, np.ndarray], np.ndarray]:
    """Gap rows, bad quote volumes and bad trade counts, all in rows 40 to 80 of the coins 0 to 7."""
    fields = ft.panel_fields(panel)
    broken = trades.copy()
    for name in ft.FIELDS:
        fields[name][40:43, 0] = np.nan
    broken[40:43, 0] = np.nan
    fields["quote_volume"][50, 1] = np.nan
    fields["quote_volume"][55, 2] = 0.0
    fields["quote_volume"][60, 3] = -5.0
    fields["volume"][75, 6] = 0.0
    fields["quote_volume"][80, 7] = np.inf
    broken[65, 4] = 0.0
    broken[70, 5] = np.nan
    return fields, broken


# Helpers: independent loops (plain Python, no vectorised code)


def loop_expected(
    market: feat.ActivityMarket, rank: np.ndarray, signal: str, L: int, masked: tuple[str, ...]
) -> tuple[dict[str, int], dict[str, str | None], dict[tuple[int, int, int], str | None]]:
    """Month-end counts, first fresh day by universe and first candidate day by (hold, delay, universe)."""
    panel, trades = market.panel, market.trades
    n_days, n_coins = panel.open.shape
    labels = [str(np.datetime64(int(d), "ms").astype("datetime64[M]")) for d in panel.days]
    names = [str(np.datetime64(int(d), "ms").astype("datetime64[D]")) for d in panel.days]
    ok = [
        [ft.loop_usable(panel, trades, signal, t, i) and labels[t] not in masked for i in range(n_coins)]
        for t in range(n_days)
    ]
    width = L + 60
    fresh = [
        [t >= width - 1 and all(ok[s][i] for s in range(t - width + 1, t + 1)) for i in range(n_coins)]
        for t in range(n_days)
    ]
    month_end: dict[str, int] = {}
    for t in range(n_days):
        if t == n_days - 1 or labels[t + 1] != labels[t]:
            month_end[labels[t]] = sum(fresh[t])
    first_fresh = {str(U): loop_first(fresh, rank, names, U) for U in decl.UNIVERSES}
    first_candidate: dict[tuple[int, int, int], str | None] = {}
    for H in decl.HOLDS:
        for delay in decl.DELAYS:
            k = L + H + delay + 61
            lags = (k, k + L, k + 2 * L)
            flags = [
                [fresh[t][i] and all(t - lag >= 0 and fresh[t - lag][i] for lag in lags) for i in range(n_coins)]
                for t in range(n_days)
            ]
            for U in decl.UNIVERSES:
                first_candidate[(H, delay, U)] = loop_first(flags, rank, names, U)
    return month_end, first_fresh, first_candidate


def loop_first(flags: list[list[bool]], rank: np.ndarray, names: list[str], universe: int) -> str | None:
    for t, row in enumerate(flags):
        count = sum(1 for i, flag in enumerate(row) if flag and rank[t, i] <= universe)
        if count >= book.MIN_CANDIDATES:
            return names[t]
    return None


# 1 and 2. The base and the key set


def test_01_the_base_ties_to_x1() -> None:
    market = clean_market(12, 91)
    result = pre.preflight_as1(market, WMASK, ALL)
    x1 = x1_preflight.preflight(market.universe)
    assert result["base"] == {k: v for k, v in x1.items() if k not in ("label", "notes", "signalAvailability")}
    assert set(result["base"]) == {"summary", "months", "universeDiffMonth", "missingBars", "fundingGaps", "reader"}
    assert set(result) == {"base", "as1"}
    assert json.loads(pre.preflight_json(result)) == result


def test_02_the_key_set() -> None:
    result = result_of(clean_market(12, 91), WMASK)
    assert set(result) == {
        "keptSignals",
        "windows",
        "usable",
        "defects",
        "perCoin",
        "blockedWindows",
        "availability",
        "availabilityNote",
    }
    assert result["keptSignals"] == ["avol", "ats", "vret"]
    for signal in ALL:
        assert result["windows"][signal] == {"firstMonth": "2024-02", "maskedMonths": ["2024-01"]}
    lookbacks = {"avol": {"1", "3", "7", "14", "30"}, "ats": {"1", "3", "7", "14", "30"}, "vret": {"7", "14", "30"}}
    assert {signal: set(result["availability"][signal]) for signal in ALL} == lookbacks
    inner = 0
    for signal in ALL:
        for entry in result["availability"][signal].values():
            assert set(entry) == {"monthEnd", "firstDayWith10Fresh", "firstDayWith10Candidates"}
            assert set(entry["firstDayWith10Fresh"]) == set(UNIVERSE_KEYS)
            assert set(entry["firstDayWith10Candidates"]) == set(CANDIDATE_KEYS)
            for key, universes in entry["firstDayWith10Candidates"].items():
                assert set(universes) == ({"30", "50"} if key.startswith("H1-") else set(UNIVERSE_KEYS))
                inner += len(universes)
    assert inner == 13 * 16
    assert "firstDayWith10" not in all_keys(result)


# 3 to 6. Defects, blocked windows and masked months


def test_03_usable_identities_and_per_coin_counts() -> None:
    names = ft.symbol_names(12)
    result = result_of(ft.market_of(defect_frames()), WMASK)
    for signal in ALL:
        block = result["usable"][signal]
        assert block["barDays"] == 12 * 91 - 1
        assert block["usableDays"] == block["barDays"] - block["defectDays"] - block["maskedDays"]
        assert sum(result["defects"][signal].values()) == block["defectDays"]
    for signal in ("avol", "vret"):
        assert result["usable"][signal]["defectDays"] == 2
        assert result["usable"][signal]["maskedDays"] == 371
        assert result["usable"][signal]["usableDays"] == 718
        assert result["defects"][signal] == {"quoteVolumeNotFinite": 0, "quoteVolumeNegative": 0, "quoteVolumeZero": 2}
    assert result["usable"]["ats"]["defectDays"] == 7
    assert result["usable"]["ats"]["maskedDays"] == 370
    assert result["usable"]["ats"]["usableDays"] == 714
    assert result["defects"]["ats"] == {
        "quoteVolumeNotFinite": 0,
        "quoteVolumeNegative": 0,
        "quoteVolumeZero": 2,
        "tradesNotFinite": 2,
        "tradesNegative": 1,
        "tradesZero": 2,
    }
    per_coin = result["perCoin"]
    assert per_coin[names[0]] == {"avolDefectDays": 1, "atsDefectDays": 5, "vretDefectDays": 1}
    assert per_coin[names[1]] == {"avolDefectDays": 1, "atsDefectDays": 2, "vretDefectDays": 1}
    for name in names[2:]:
        assert per_coin[name] == {"avolDefectDays": 0, "atsDefectDays": 0, "vretDefectDays": 0}
    for signal in ALL:
        assert sum(c[f"{signal}DefectDays"] for c in per_coin.values()) == result["usable"][signal]["defectDays"]


def test_04_the_classes_by_hand() -> None:
    nan, inf = math.nan, math.inf
    base = (100.0, 120.0, 80.0, 100.0)
    rows = [
        (*base, 10.0, 100.0, 10.0),
        (*base, 10.0, nan, 10.0),
        (*base, 10.0, -1.0, 10.0),
        (*base, 10.0, 0.0, 10.0),
        (*base, 10.0, inf, 10.0),
        (*base, 10.0, -inf, 10.0),
        (*base, 10.0, 100.0, nan),
        (*base, 10.0, 100.0, -1.0),
        (*base, 10.0, 100.0, 0.0),
        (*base, 10.0, 100.0, inf),
        (nan, nan, nan, nan, nan, nan, nan),
        (*base, 0.0, 0.0, 0.0),
        (*base, 10.0, 100.0, 2.5),
    ]
    panel, trades = ft.hand_panel(rows)
    masks = pre.defect_masks(panel, trades)
    bar = np.isfinite(panel.open) & (panel.volume > 0)
    assert [int(r) for r in np.flatnonzero(bar[:, 0])] == [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 12]

    def rows_of(signal: str, name: str) -> list[int]:
        return [int(r) for r in np.flatnonzero(masks[signal][name][:, 0])]

    for signal in ("avol", "vret"):
        assert tuple(masks[signal]) == pre.QUOTE_CLASSES
        assert rows_of(signal, "quoteVolumeNotFinite") == [1, 4, 5]
        assert rows_of(signal, "quoteVolumeNegative") == [2]
        assert rows_of(signal, "quoteVolumeZero") == [3]
    assert tuple(masks["ats"]) == (*pre.QUOTE_CLASSES, *pre.TRADES_CLASSES)
    assert rows_of("ats", "quoteVolumeNotFinite") == [1, 4, 5]
    assert rows_of("ats", "tradesNotFinite") == [6, 9]
    assert rows_of("ats", "tradesNegative") == [7]
    assert rows_of("ats", "tradesZero") == [8]
    usable = feat.usable_days(panel, trades)
    assert [int(r) for r in np.flatnonzero(usable["avol"][:, 0])] == [0, 6, 7, 8, 9, 12]
    assert [int(r) for r in np.flatnonzero(usable["vret"][:, 0])] == [0, 6, 7, 8, 9, 12]
    assert [int(r) for r in np.flatnonzero(usable["ats"][:, 0])] == [0, 12]
    for signal in ALL:
        stacked = np.stack(list(masks[signal].values()))
        assert stacked.sum(axis=0).max() == 1
        np.testing.assert_array_equal(stacked.any(axis=0), bar & ~usable[signal])
        assert not stacked[:, 12, 0].any()


def test_05_blocked_windows_by_hand() -> None:
    names = ft.symbol_names(12)
    result = result_of(ft.market_of(blocked_frames(defect=True)), W3("2024-01"))
    assert result["blockedWindows"]["avol"] == {"1": 30, "3": 30, "7": 30, "14": 27, "30": 11}
    assert result["blockedWindows"]["ats"] == {"1": 60, "3": 60, "7": 60, "14": 54, "30": 22}
    assert result["blockedWindows"]["vret"] == {"7": 30, "14": 27, "30": 11}
    assert result["perCoin"][names[0]]["avolDefectDays"] == 1
    assert result["perCoin"][names[2]] == {"avolDefectDays": 0, "atsDefectDays": 0, "vretDefectDays": 0}
    assert result["perCoin"][names[3]] == {"avolDefectDays": 0, "atsDefectDays": 0, "vretDefectDays": 0}
    clean = result_of(ft.market_of(blocked_frames(defect=False)), W3("2024-01"))
    for signal in ALL:
        assert set(clean["blockedWindows"][signal].values()) == {0}


def test_06_masked_months_block_the_windows() -> None:
    result = result_of(clean_market(12, 100), WMASK)
    assert result["blockedWindows"]["avol"] == {"1": 372, "3": 372, "7": 372, "14": 324, "30": 132}
    assert result["blockedWindows"]["ats"] == {"1": 372, "3": 372, "7": 372, "14": 324, "30": 132}
    assert result["blockedWindows"]["vret"] == {"7": 372, "14": 324, "30": 132}
    for signal in ALL:
        assert result["usable"][signal]["maskedDays"] == 12 * 31
        assert result["usable"][signal]["defectDays"] == 0


# 7 to 11. Availability


def test_07_availability_in_a_clean_world() -> None:
    result = result_of(clean_market(12, 130), W3("2024-01"))
    month_end = {"2024-01": 0, "2024-02": 0, "2024-03": 12, "2024-04": 12, "2024-05": 12}
    first_fresh = {1: "2024-03-01", 3: "2024-03-03", 7: "2024-03-07", 14: "2024-03-14", 30: "2024-03-30"}
    for signal, L in PAIRS:
        entry = result["availability"][signal][str(L)]
        assert entry["monthEnd"] == month_end, (signal, L)
        assert entry["firstDayWith10Fresh"] == dict.fromkeys(UNIVERSE_KEYS, first_fresh[L]), (signal, L)
        for H in decl.HOLDS:
            for delay in decl.DELAYS:
                expected = candidates_expected(4 * L + H + delay + 120, 129, H)
                assert entry["firstDayWith10Candidates"][f"H{H}-d{delay}"] == expected, (signal, L, H, delay)
    one = result["availability"]["avol"]["1"]["firstDayWith10Candidates"]
    assert one["H1-d0"] == {"30": "2024-05-05", "50": "2024-05-05"}
    assert one["H1-d1"] == {"30": "2024-05-06", "50": "2024-05-06"}
    assert one["H7-d0"] == {"30": None, "50": None, "100": None}
    assert result["availability"]["ats"]["1"]["firstDayWith10Candidates"]["H1-d0"] == one["H1-d0"]


def test_08_a_late_tenth_coin() -> None:
    result = result_of(late_market(nine=False), W3("2024-01"))
    first_fresh = {1: "2024-04-15", 3: "2024-04-17", 7: "2024-04-21", 14: "2024-04-28", 30: "2024-05-14"}
    month_one = {"2024-01": 0, "2024-02": 0, "2024-03": 9, "2024-04": 10, "2024-05": 10, "2024-06": 10, "2024-07": 10}
    month_thirty = dict(month_one, **{"2024-04": 9})
    for signal, L in PAIRS:
        entry = result["availability"][signal][str(L)]
        assert first_fresh[L] == day_of(104 + L)
        assert entry["firstDayWith10Fresh"] == dict.fromkeys(UNIVERSE_KEYS, first_fresh[L]), (signal, L)
        for H in decl.HOLDS:
            for delay in decl.DELAYS:
                expected = candidates_expected(165 + 4 * L + H + delay, 199, H)
                assert entry["firstDayWith10Candidates"][f"H{H}-d{delay}"] == expected, (signal, L, H, delay)
    assert result["availability"]["avol"]["1"]["monthEnd"] == month_one
    assert result["availability"]["avol"]["30"]["monthEnd"] == month_thirty
    avol_one = result["availability"]["avol"]["1"]["firstDayWith10Candidates"]
    assert avol_one["H1-d0"]["30"] == "2024-06-19"
    assert avol_one["H1-d1"]["30"] == "2024-06-20"
    assert avol_one["H7-d0"]["30"] == "2024-06-25"
    assert avol_one["H28-d0"]["30"] == "2024-07-16"
    assert avol_one["H28-d1"]["30"] == "2024-07-17"
    avol_three = result["availability"]["avol"]["3"]["firstDayWith10Candidates"]
    assert avol_three["H1-d0"]["30"] == "2024-06-27"
    assert avol_three["H28-d1"]["30"] is None
    avol_seven = result["availability"]["avol"]["7"]["firstDayWith10Candidates"]
    assert avol_seven["H1-d0"]["30"] == "2024-07-13"
    assert avol_seven["H1-d1"]["30"] == "2024-07-14"
    assert avol_seven["H7-d0"]["30"] is None
    assert result["availability"]["vret"]["7"]["firstDayWith10Candidates"]["H1-d0"]["30"] == "2024-07-13"
    short = result_of(late_market(nine=True), W3("2024-01"))
    for signal, L in PAIRS:
        entry = short["availability"][signal][str(L)]
        assert set(entry["firstDayWith10Fresh"].values()) == {None}
        for universes in entry["firstDayWith10Candidates"].values():
            assert set(universes.values()) == {None}


def test_09_a_defect_binds_its_own_signal() -> None:
    assert len(REQUIRED_COINS) == 10
    names = ft.symbol_names(10)
    frames = ft.make_frames(SEED_ONE, 10, 140, ft.D0_2024)
    ft.edit(frames, names[0], 20, trades=0.0)
    result = result_of(ft.market_of(frames), W3("2024-01"))
    for signal, L in PAIRS:
        entry = result["availability"][signal][str(L)]
        row = L + 80 if signal == "ats" else L + 59
        assert entry["firstDayWith10Fresh"] == dict.fromkeys(UNIVERSE_KEYS, day_of(row)), (signal, L)
        for H in decl.HOLDS:
            for delay in decl.DELAYS:
                first = 4 * L + H + delay + 120
                expected = candidates_expected(first, 139, H) if signal != "ats" else candidates_expected(999, 139, H)
                assert entry["firstDayWith10Candidates"][f"H{H}-d{delay}"] == expected, (signal, L, H, delay)
    ats = result["availability"]["ats"]
    assert [ats[str(L)]["firstDayWith10Fresh"]["30"] for L in (1, 3, 7, 14, 30)] == [
        "2024-03-22",
        "2024-03-24",
        "2024-03-28",
        "2024-04-04",
        "2024-04-20",
    ]
    avol_one = result["availability"]["avol"]["1"]
    assert avol_one["firstDayWith10Fresh"]["30"] == "2024-03-01"
    assert avol_one["firstDayWith10Candidates"]["H1-d0"]["30"] == "2024-05-05"
    assert avol_one["firstDayWith10Candidates"]["H1-d1"]["30"] == "2024-05-06"
    assert avol_one["firstDayWith10Candidates"]["H7-d0"]["30"] == "2024-05-11"
    assert result["availability"]["vret"]["7"]["firstDayWith10Fresh"]["30"] == "2024-03-07"
    assert set(result["availability"]["ats"]["1"]["firstDayWith10Candidates"]["H1-d0"].values()) == {None}


def test_10_a_universe_that_binds() -> None:
    names = ft.symbol_names(36)
    frames = ft.make_frames(SEED_ONE, 36, 200, ft.D0_2024)
    counted = {*names[:9], names[30]}
    for i, name in enumerate(names):
        frames[name]["quoteVolume"] = 1000.0 - 10.0 * i
        if name not in counted:
            frames[name]["trades"] = math.nan
    market = ft.market_of(frames)
    rank = book.decision_ranks(market.panel)
    by_name = {name: float(rank[60, j]) for j, name in enumerate(market.panel.symbols)}
    assert by_name[names[0]] == 1.0
    assert by_name[names[30]] == 31.0
    result = result_of(market, W3("2024-01"))
    ats = result["availability"]["ats"]["1"]
    assert ats["firstDayWith10Fresh"] == {"30": None, "50": "2024-03-01", "100": "2024-03-01"}
    assert ats["firstDayWith10Candidates"]["H1-d0"] == {"30": None, "50": "2024-05-05"}
    assert ats["firstDayWith10Candidates"]["H7-d0"] == {"30": None, "50": "2024-05-11", "100": "2024-05-11"}
    avol = result["availability"]["avol"]["1"]
    assert avol["firstDayWith10Fresh"] == dict.fromkeys(UNIVERSE_KEYS, "2024-03-01")
    assert avol["firstDayWith10Candidates"]["H1-d0"] == {"30": "2024-05-05", "50": "2024-05-05"}


def test_11_independent_loops() -> None:
    market = messy_market()
    result = result_of(market, WMASK)
    rank = book.decision_ranks(market.panel)
    fresh_days: list[str | None] = []
    candidate_days: list[str | None] = []
    for signal, L in PAIRS:
        month_end, first_fresh, first_candidate = loop_expected(market, rank, signal, L, ("2024-01",))
        entry = result["availability"][signal][str(L)]
        assert entry["monthEnd"] == month_end, (signal, L)
        assert entry["firstDayWith10Fresh"] == first_fresh, (signal, L)
        fresh_days += list(first_fresh.values())
        entries = 0
        for H in decl.HOLDS:
            for delay in decl.DELAYS:
                got = entry["firstDayWith10Candidates"][f"H{H}-d{delay}"]
                assert set(got) == set(universe_keys(H))
                for U in decl.UNIVERSES:
                    if str(U) in got:
                        assert got[str(U)] == first_candidate[(H, delay, U)], (signal, L, H, delay, U)
                        candidate_days.append(got[str(U)])
                        entries += 1
        assert entries == 16
    assert any(day is not None for day in fresh_days)
    assert any(day is None for day in fresh_days)
    assert any(day is not None for day in candidate_days)
    assert any(day is None for day in candidate_days)
    assert len(candidate_days) == 13 * 16
    ats = result["availability"]["ats"]["1"]["firstDayWith10Fresh"]
    avol = result["availability"]["avol"]["1"]["firstDayWith10Fresh"]
    assert ats != avol
    assert any(
        v is not None for L in ("1", "3") for v in result["availability"]["ats"][L]["firstDayWith10Fresh"].values()
    )


# 12 to 15. Fresh, candidates, window length and lags


def test_12_fresh_equals_the_finite_scores() -> None:
    panel0, trades0 = ft.random_inputs(SEED_LOOP, 160, 12)
    fields, trades = damage(panel0, trades0)
    panel = ft.build_panel(panel0, fields)
    masks = {signal: ("2024-01",) for signal in decl.SIGNALS}
    usable = feat.usable_days(panel, trades, masks)
    scores = feat.scores_from_activity(panel, trades, masked_months=masks)
    for signal, L in PAIRS:
        got = pre.fresh_mask(usable[signal], L)
        want = np.isfinite(feat.signal_matrix(scores, signal, L))
        np.testing.assert_array_equal(got, want)
        assert got.any(), (signal, L)
        assert not got.all(), (signal, L)


def test_13_candidates_equal_the_engines_restrict() -> None:
    panel0, trades0 = ft.random_inputs(SEED_LOOP, 400, 12)
    fields, trades = damage(panel0, trades0)
    days = ft.D0_2020 + np.arange(400, dtype=np.int64) * ft.DAY
    panel = book.Panel(days=days, symbols=panel0.symbols, **fields)
    masks = {signal: ("2020-02",) for signal in decl.SIGNALS}
    usable = feat.usable_days(panel, trades, masks)
    scores = feat.scores_from_activity(panel, trades, masked_months=masks)
    cases = [(signal, L, H, delay) for signal, L in PAIRS for H, delay in ((7, 1), (1, 0))]
    cases += [(signal, 30, 28, 1) for signal in decl.SIGNALS]
    for signal, L, H, delay in cases:
        fresh = pre.fresh_mask(usable[signal], L)
        got = pre.candidate_mask(fresh, pre.grid_lags(signal, L, H, delay))
        carrier_cell = book.Cell("res", L, 0, "mom", H, 30, "q5", delay)
        score = feat.signal_matrix(scores, signal, L)
        want = np.isfinite(book.restrict(score, book.stale_lags(carrier_cell)))
        np.testing.assert_array_equal(got, want)
        assert got.any(), (signal, L, H, delay)


def test_14_window_length_and_the_candidate_mask_by_hand() -> None:
    usable = np.ones((130, 2), dtype=bool)
    usable[50, 0] = False
    one = pre.fresh_mask(usable, 1)
    assert [int(np.flatnonzero(one[:, j])[0]) for j in (0, 1)] == [111, 60]
    thirty = pre.fresh_mask(usable, 30)
    assert not thirty[:, 0].any()
    assert int(np.flatnonzero(thirty[:, 1])[0]) == 89
    assert np.flatnonzero(pre.fresh_mask(np.ones((61, 1), dtype=bool), 1)).tolist() == [60]
    assert not pre.fresh_mask(np.ones((60, 1), dtype=bool), 1).any()
    fresh = np.zeros((20, 3), dtype=bool)
    fresh[4:, 0] = True
    fresh[7:, 1] = True
    before = fresh.copy()
    cand = pre.candidate_mask(fresh, (2, 3, 5))
    assert [int(np.flatnonzero(cand[:, j])[0]) for j in (0, 1)] == [9, 12]
    assert cand[9:, 0].all()
    assert cand[12:, 1].all()
    assert not cand[:, 2].any()
    np.testing.assert_array_equal(fresh, before)
    kept = usable.copy()
    pre.fresh_mask(usable, 7)
    np.testing.assert_array_equal(usable, kept)
    for bad in (0, True, 1.5):
        with pytest.raises(ValueError, match="L must be"):
            pre.fresh_mask(usable, bad)  # type: ignore[arg-type]


def test_15_the_lags() -> None:
    seen = 0
    largest = {0: 0, 1: 0}
    for signal, L in PAIRS:
        for H in decl.HOLDS:
            for U in decl.UNIVERSES:
                if U == decl.EXCLUDED_UNIVERSE and H == decl.EXCLUDED_HOLD:
                    continue
                for delay in decl.DELAYS:
                    k = L + H + delay + 61
                    lags = pre.grid_lags(signal, L, H, delay)
                    assert lags == (k, k + L, k + 2 * L)
                    largest[delay] = max(largest[delay], max(lags))
                    seen += 1
    assert seen == 208
    assert largest == {0: 179, 1: 180}
    assert pre.grid_lags("avol", 1, 1, 0) == (63, 64, 65)


# 16 and 17. Kept signals and masks per signal


def test_16_kept_signals_and_refusals() -> None:
    market = clean_market(12, 91)
    result = pre.preflight_as1(market, W3("2024-01"), ("ats",))["as1"]
    assert result["keptSignals"] == ["ats"]
    for block in ("usable", "defects", "blockedWindows", "availability", "windows"):
        assert set(result[block]) == {"ats"}, block
    assert all(counts == {"atsDefectDays": 0} for counts in result["perCoin"].values())
    with pytest.raises(ValueError, match="windows lack"):
        pre.preflight_as1(market, {"avol": ("2024-01", ())}, ("ats",))
    with pytest.raises(ValueError, match="at least one"):
        pre.preflight_as1(market, W3("2024-01"), ())
    with pytest.raises(ValueError):
        pre.preflight_as1(market, W3("2024-01"), "ats")
    with pytest.raises(ValueError):
        pre.preflight_as1(market, W3("2024-01"), ("x",))
    with pytest.raises(ValueError, match="ActivityMarket"):
        pre.preflight_as1(SimpleNamespace(), W3("2024-01"), ALL)  # type: ignore[arg-type]


def test_17_masks_apply_per_signal() -> None:
    windows = {"avol": ("2024-02", ()), "ats": ("2024-02", ("2024-01",)), "vret": ("2024-02", ())}
    result = result_of(clean_market(12, 100), windows)
    assert result["usable"]["ats"]["maskedDays"] == 372
    assert result["usable"]["avol"]["maskedDays"] == 0
    assert result["usable"]["vret"]["maskedDays"] == 0
    ats = result["availability"]["ats"]["1"]
    avol = result["availability"]["avol"]["1"]
    assert ats["monthEnd"]["2024-03"] == 0
    assert avol["monthEnd"]["2024-03"] == 12
    assert ats["monthEnd"]["2024-04"] == 12
    assert avol["monthEnd"]["2024-04"] == 12
    assert ats["firstDayWith10Fresh"]["30"] == "2024-04-01"
    assert avol["firstDayWith10Fresh"]["30"] == "2024-03-01"


# 18 to 20. The sealed span, no return and no price, determinism


def test_18_the_sealed_span(monkeypatch: pytest.MonkeyPatch) -> None:
    valid = edge_market(SEED_CLEAN)
    assert iso_day(int(valid.panel.days[-1])) == "2024-12-31"
    assert pre.preflight_as1(valid, W3("2024-01"), ALL)["as1"]["keptSignals"] == ["avol", "ats", "vret"]
    sealed = with_extra_day(valid)
    assert iso_day(int(sealed.panel.days[-1])) == "2025-01-01"

    def reached(universe: Any) -> dict[str, Any]:
        raise AssertionError("the base was reached")

    monkeypatch.setattr(x1_preflight, "preflight", reached)
    with pytest.raises(AssertionError, match="reached"):
        pre.preflight_as1(valid, W3("2024-01"), ALL)
    with pytest.raises(ValueError, match="sealed"):
        pre.preflight_as1(sealed, W3("2024-01"), ALL)
    with pytest.raises(ValueError, match="sealed"):
        pre.preflight_as1(sealed, {}, ())
    frames = ft.make_frames(SEED_CLEAN, 10, 2, ft.D0_2024 + 365 * ft.DAY)
    assert int(frames["BTCUSDT"]["openTime"].iloc[1]) == ft.D0_2024 + 366 * ft.DAY
    with pytest.raises(UniverseError):
        ft.market_of(frames)


def test_19_no_return_and_no_price() -> None:
    names = ft.symbol_names(12)
    frames_a = ft.make_frames(SEED_PRICE, 12, 130, ft.D0_2024)
    frames_b = ft.make_frames(SEED_PRICE, 12, 130, ft.D0_2024)
    for frames in (frames_a, frames_b):
        ft.edit(frames, names[0], 11, quoteVolume=987654321.0, trades=76543.0)
    ft.edit(frames_a, names[0], 10, open=12345.678, high=12346.0, low=12345.0, close=12345.5)
    rng = np.random.default_rng(SEED_PRICE)
    factors = rng.uniform(0.5, 2.0, 130)
    for frame in frames_b.values():
        for column in ("open", "high", "low", "close"):
            frame[column] = frame[column].to_numpy() * factors
    text_a = pre.preflight_json(pre.preflight_as1(ft.market_of(frames_a), WMASK, ALL))
    text_b = pre.preflight_json(pre.preflight_as1(ft.market_of(frames_b), WMASK, ALL))
    assert text_a == text_b
    assert "12345.678" not in text_a
    assert "987654321" not in text_a
    assert re.search(r"\b76543\b", text_a) is None
    for leaf in all_leaves(json.loads(text_a)):
        assert leaf is None or type(leaf) in (int, str), leaf


def test_20_determinism_and_no_mutation() -> None:
    frames = ft.make_frames(SEED_CLEAN, 12, 100, ft.D0_2024)
    market = ft.market_of(frames)
    panel = market.panel
    before = {name: getattr(panel, name).copy() for name in ft.FIELDS}
    before_days, before_trades = panel.days.copy(), market.trades.copy()
    first = pre.preflight_json(pre.preflight_as1(market, WMASK, ALL))
    second = pre.preflight_json(pre.preflight_as1(market, WMASK, ALL))
    assert first == second
    reversed_frames = dict(reversed(list(frames.items())))
    assert pre.preflight_json(pre.preflight_as1(ft.market_of(reversed_frames), WMASK, ALL)) == first
    for name, array in before.items():
        np.testing.assert_array_equal(getattr(market.panel, name), array)
    np.testing.assert_array_equal(market.panel.days, before_days)
    np.testing.assert_array_equal(market.trades, before_trades)


# 21 and 22. The copies and the names


def test_21_the_copies_tie() -> None:
    panel0, _ = ft.random_inputs(SEED_LOOP, 40, 4)
    fields = ft.panel_fields(panel0)
    for name in ft.FIELDS:
        fields[name][3:6, 1] = np.nan
    fields["volume"][8, 2] = 0.0
    fields["volume"][10, 3] = np.nan
    panel = ft.build_panel(panel0, fields)
    mine = pre._bar(panel)
    np.testing.assert_array_equal(mine, feat._bar(panel))
    assert mine.any()
    assert not mine.all()
    for given, want in ((("avol", "avol", "ats"), ("avol", "ats")), (("vret",), ("vret",)), (["ats"], ("ats",))):
        assert pre._kept_names(given) == tuple(feat._check_signals(given)) == want
    for bad in ("avol", ("avol", "x")):
        with pytest.raises(ValueError):
            pre._kept_names(bad)
        with pytest.raises(ValueError):
            feat._check_signals(bad)


def test_22_the_note_and_the_names() -> None:
    assert pre.AVAILABILITY_NOTE == NOTE
    result = result_of(clean_market(12, 91), WMASK)
    assert result["availabilityNote"] == pre.AVAILABILITY_NOTE
    assert sorted(pre.__all__) == [
        "AVAILABILITY_NOTE",
        "QUOTE_CLASSES",
        "TRADES_CLASSES",
        "build_parser",
        "candidate_mask",
        "defect_masks",
        "fresh_mask",
        "grid_lags",
        "main",
        "preflight_as1",
        "preflight_json",
    ]
    for name in pre.__all__:
        assert hasattr(pre, name)
    assert pre.QUOTE_CLASSES == ("quoteVolumeNotFinite", "quoteVolumeNegative", "quoteVolumeZero")
    assert pre.TRADES_CLASSES == ("tradesNotFinite", "tradesNegative", "tradesZero")
    doc = inspect.cleandoc(pre.__doc__ or "")
    assert doc.startswith("The return-free preflight of study AS1")
    assert "SANDBOX, exploration, no claim." in doc[:200]


# 23 to 26. The command


@dataclasses.dataclass
class Env:
    bars_dir: Path
    fund_dir: Path
    bars_fp: str
    fund_fp: str
    world: dt.World
    declaration: Path
    digest: str
    market: feat.ActivityMarket


def make_sums(folder: Path, payload: bytes) -> str:
    """A pull folder that holds only a `SHA256SUMS` file, and its fingerprint."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SHA256SUMS").write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


def declaration_for(
    folder: Path,
    bars_fp: str,
    fund_fp: str,
    monkeypatch: pytest.MonkeyPatch,
    exchange_info: str = dt.HEX_C,
    tag: str = "",
) -> tuple[dt.World, Path, str]:
    """A declaration whose `fingerprints` are the given values, built with the helpers of the declaration tests."""
    folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(decl, "UM_1D_FINGERPRINT", bars_fp)
    world = dt.build_world(folder, tag=tag, exchange_info=exchange_info)
    declaration = dt.build(world, fingerprints={"um-1d": bars_fp, "um-funding": fund_fp})
    path = folder / f"declaration{tag}.json"
    return world, path, dt.write_text(path, decl.declaration_json(declaration))


def make_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    market = ft.market_of(ft.make_frames(SEED_CMD, 10, 91, ft.D0_2024))
    monkeypatch.setattr(pre, "open_market", lambda *a, **k: market)
    bars_dir = tmp_path / "pulls" / "bars"
    fund_dir = tmp_path / "pulls" / "funding"
    bars_fp = make_sums(bars_dir, b"abc  zips/a.zip\ndef  zips/b.zip\n")
    fund_fp = make_sums(fund_dir, b"ghi  zips/c.zip\n")
    world, path, digest = declaration_for(tmp_path / "decl", bars_fp, fund_fp, monkeypatch)
    return Env(bars_dir, fund_dir, bars_fp, fund_fp, world, path, digest, market)


def argv_of(
    env: Env,
    out: Path,
    *,
    digest: str | None = None,
    declaration: Path | None = None,
    classes: Path | None = None,
) -> list[str]:
    return [
        "--bars-pull",
        str(env.bars_dir),
        "--funding-pull",
        str(env.fund_dir),
        "--classes",
        str(env.world.classes_path if classes is None else classes),
        "--declaration",
        str(env.declaration if declaration is None else declaration),
        "--declaration-sha256",
        env.digest if digest is None else digest,
        "--out",
        str(out),
    ]


def run_main(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, str, str]:
    code = pre.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_23_the_command(tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    env = make_env(tmp_path, monkeypatch)
    out = tmp_path / "preflight.json"
    code, stdout, err = run_main(capsys, argv_of(env, out))
    assert code == 0, err
    result = json.loads(out.read_text(encoding="utf-8"))
    assert stdout.splitlines() == [
        f"out {out}",
        f"sha256 {hashlib.sha256(out.read_bytes()).hexdigest()}",
        "months 3",
        "coins 10",
        f"symbols {len(REQUIRED_COINS)}",
        "kept avol,ats,vret",
    ]
    assert result["base"]["summary"]["symbolsWithBars"] == 10
    assert len(result["base"]["months"]) == 3
    assert result["as1"]["keptSignals"] == ["avol", "ats", "vret"]
    assert result["as1"]["windows"]["ats"]["firstMonth"] == "2020-09"
    assert out.read_text(encoding="utf-8") == pre.preflight_json(result)
    for name in ft.symbol_names(10):
        assert name not in stdout


def test_24_command_refusals(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)
    out = tmp_path / "preflight.json"
    # A wrong declaration hash.
    wrong = tmp_path / "wrong.json"
    code, stdout, err = run_main(capsys, argv_of(env, wrong, digest=dt.HEX_A))
    assert (code, stdout) == (2, "")
    assert err != ""
    assert not wrong.exists()
    # An existing output file is never overwritten.
    code, stdout, err = run_main(capsys, argv_of(env, out))
    assert code == 0, err
    first = out.read_bytes()
    code, stdout, err = run_main(capsys, argv_of(env, out))
    assert (code, stdout) == (2, "")
    assert err != ""
    assert out.read_bytes() == first
    # A declaration made with another classes file.
    other, other_path, other_digest = declaration_for(
        tmp_path / "decl", env.bars_fp, env.fund_fp, monkeypatch, exchange_info=dt.HEX_E, tag="-other"
    )
    assert other.classes.file_sha256 != env.world.classes.file_sha256
    mismatch = tmp_path / "mismatch.json"
    code, stdout, err = run_main(capsys, argv_of(env, mismatch, digest=other_digest, declaration=other_path))
    assert (code, stdout) == (2, "")
    assert "classes file" in err
    assert not mismatch.exists()
    # A classes file that is not valid JSON.
    bad_classes = tmp_path / "bad_classes.json"
    bad_classes.write_text("not json", encoding="utf-8")
    broken = tmp_path / "broken.json"
    code, stdout, err = run_main(capsys, argv_of(env, broken, classes=bad_classes))
    assert (code, stdout) == (2, "")
    assert err != ""
    assert not broken.exists()
    # A missing option is an argparse usage error.
    argv = argv_of(env, tmp_path / "missing.json")
    index = argv.index("--out")
    del argv[index : index + 2]
    with pytest.raises(SystemExit) as info:
        pre.main(argv)
    assert info.value.code == 2
    capsys.readouterr()


def test_25_command_fingerprints(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)
    code, _, err = run_main(capsys, argv_of(env, tmp_path / "a.json"))
    assert code == 0, err
    # The um-1d value of the declaration differs.
    _, path_b, digest_b = declaration_for(tmp_path / "b", "f" * 64, env.fund_fp, monkeypatch)
    out_b = tmp_path / "b.json"
    code, stdout, err = run_main(capsys, argv_of(env, out_b, digest=digest_b, declaration=path_b))
    assert (code, stdout) == (2, "")
    assert "um-1d" in err
    assert "um-funding" not in err
    assert not re.search(r"[0-9a-f]{64}", err)
    assert err.count("\n") == 1
    # The um-funding value differs.
    _, path_c, digest_c = declaration_for(tmp_path / "c", env.bars_fp, "e" * 64, monkeypatch)
    out_c = tmp_path / "c.json"
    code, stdout, err = run_main(capsys, argv_of(env, out_c, digest=digest_c, declaration=path_c))
    assert (code, stdout) == (2, "")
    assert "um-funding" in err
    assert not re.search(r"[0-9a-f]{64}", err)
    # A funding folder without SHA256SUMS.
    (env.fund_dir / "SHA256SUMS").unlink()
    out_d = tmp_path / "d.json"
    code, stdout, err = run_main(capsys, argv_of(env, out_d))
    assert (code, stdout) == (2, "")
    assert "um-funding" in err
    for out in (out_b, out_c, out_d):
        assert not out.exists()


def raising(exc: BaseException) -> Callable[..., Any]:
    def call(*args: Any, **kwargs: Any) -> Any:
        raise exc

    return call


class Handle:
    """A wrapper of a real file handle that fails on the write or at the close."""

    def __init__(self, real: Any, kind: str) -> None:
        self.real = real
        self.kind = kind

    def __enter__(self) -> Handle:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.real.close()
        if self.kind == "close":
            raise OSError("the close failed")

    def write(self, data: bytes) -> int:
        if self.kind == "write":
            raise OSError("the write failed")
        return self.real.write(data)


def failing_path(kind: str) -> type[Path]:
    class FailingPath(Path):
        def open(self, mode: str = "r", *args: Any, **kwargs: Any) -> Any:  # type: ignore[override]
            return Handle(Path.open(self, mode), kind)

    return FailingPath


def test_26_command_failures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(tmp_path, monkeypatch)
    out = tmp_path / "failed.json"
    paths = f"{env.bars_dir} {env.fund_dir}"
    failures: list[tuple[BaseException, str]] = [
        (ReaderError("x"), f"ReaderError {paths}\n"),
        (UniverseError("y"), "y\n"),
        (ValueError("row 12345.678"), f"ValueError {paths}\n"),
        (zipfile.BadZipFile("z"), f"BadZipFile {paths}\n"),
        (zlib.error("w"), f"error {paths}\n"),
        (KeyError("k"), "'k'\n"),
        (OSError("o"), "o\n"),
    ]
    for exc, line in failures:
        monkeypatch.setattr(pre, "open_market", raising(exc))
        code, stdout, err = run_main(capsys, argv_of(env, out))
        assert (code, stdout) == (2, ""), exc
        assert err == line, exc
        assert "12345.678" not in err
        assert not out.exists()
    # A market whose last day is 2025-01-01 is refused by the preflight itself.
    sealed = with_extra_day(edge_market(SEED_CMD, 10))
    monkeypatch.setattr(pre, "open_market", lambda *a, **k: sealed)
    code, stdout, err = run_main(capsys, argv_of(env, out))
    assert (code, stdout) == (2, "")
    assert "sealed" in err
    assert not out.exists()
    # A failed write and a failed close leave no file, and an existing file is left as it is.
    for kind in ("write", "close"):
        target = tmp_path / f"{kind}.json"
        monkeypatch.setattr(pre, "Path", failing_path(kind))
        with pytest.raises(OSError, match="failed"):
            pre._write_new(target, "text")
        assert not target.exists(), kind
    kept = tmp_path / "kept.json"
    kept.write_bytes(b"kept bytes")
    for kind in ("write", "close"):
        monkeypatch.setattr(pre, "Path", failing_path(kind))
        with pytest.raises(FileExistsError):
            pre._write_new(kept, "text")
        assert kept.read_bytes() == b"kept bytes"
    monkeypatch.setattr(pre, "Path", Path)
    assert pre._write_new(tmp_path / "plain.json", "text") == b"text"


# 27 and 28. The source and the seeds of the test file


ALLOWED_IMPORTS = frozenset(
    {
        "from __future__ import annotations",
        "import argparse",
        "import hashlib",
        "import json",
        "import sys",
        "import zipfile",
        "import zlib",
        "from collections.abc import Iterable",
        "from collections.abc import Mapping",
        "from collections.abc import Sequence",
        "from pathlib import Path",
        "from typing import Any",
        "import numpy as np",
        "from sandbox import EXPLORE_END_MS",
        "from sandbox import book",
        "from sandbox import x1_preflight",
        "from sandbox import as1_declaration as decl",
        "from sandbox.as1_features import ActivityMarket",
        "from sandbox.as1_features import open_market",
        "from sandbox.as1_features import usable_days",
        *(
            f"from sandbox.x1_universe import {name}"
            for name in (
                "BARS_DATASET",
                "FUNDING_DATASET",
                "Classes",
                "ReaderError",
                "UniverseError",
                "included_symbols",
                "iso_day",
                "load_classes",
            )
        ),
        *(f"from sandbox.xs2_features import {name}" for name in ("month_ends", "pull_fingerprint", "window_all")),
    }
)
FORBIDDEN_TOKENS = (
    "takerBuyVolume",
    "taker",
    "default_rng",
    "seed",
    "cell_id",
    "line_id",
    "carrier",
    "x1-res",
    "x1-placebo",
    "STUDY_ID",
    "__file__",
    "scores_from_activity",
    "signal_matrix",
    "rolling_median",
    "random",
    "read_text",
    "read_bytes",
)
FORBIDDEN_NP = frozenset(
    {"log", "log1p", "exp", "median", "mean", "std", "var", "diff", "cumprod", "nanmean", "nanmedian"}
)
SEALED_RULE = r"environ|getenv|argv|argparse|add_argument|config\[|\.get\("


class SourceChecker(ast.NodeVisitor):
    """Collects the problems of rules (a), (b), (c), (f) and (g) of test 27 in one pass."""

    def __init__(self) -> None:
        self.stack: list[str] = []
        self.problems: list[str] = []

    def where(self) -> str | None:
        return self.stack[-1] if self.stack else None

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            text = f"import {alias.name}" + (f" as {alias.asname}" if alias.asname else "")
            if text not in ALLOWED_IMPORTS:
                self.problems.append(text)
            if alias.name.startswith("_"):
                self.problems.append(f"underscore import {alias.name}")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            text = f"from {node.module} import {alias.name}" + (f" as {alias.asname}" if alias.asname else "")
            if text not in ALLOWED_IMPORTS:
                self.problems.append(text)
            if alias.name.startswith("_"):
                self.problems.append(f"underscore import {alias.name}")

    def visit_Attribute(self, node: ast.Attribute) -> None:
        where, attr = self.where(), node.attr
        if attr in {"close", "high", "low", "read_text", "read_bytes"}:
            self.problems.append(f"attribute {attr}")
        if attr == "volume" and where != "_bar":
            self.problems.append("volume outside _bar")
        if attr == "quote_volume" and where != "defect_masks":
            self.problems.append("quote_volume outside defect_masks")
        if attr == "open":
            value = node.value
            is_path = isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "Path"
            if not (where == "_bar" or (where == "_write_new" and is_path)):
                self.problems.append("open outside _bar and _write_new")
        if isinstance(node.value, ast.Name) and node.value.id == "panel":
            allowed = {"days", "symbols"}
            if where == "_bar":
                allowed |= {"open", "volume"}
            if where == "defect_masks":
                allowed |= {"quote_volume"}
            if attr not in allowed:
                self.problems.append(f"panel.{attr} in {where}")
        if isinstance(node.value, ast.Name) and node.value.id == "np" and attr in FORBIDDEN_NP:
            self.problems.append(f"np.{attr}")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Name) and node.func.id == "open":
            self.problems.append("call of open")
        if isinstance(node.func, ast.Name) and node.func.id == "print":
            if not any(name in ("_run_preflight", "_fail") for name in self.stack):
                self.problems.append("print outside _run_preflight and _fail")
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        value = node.value
        if type(value) is int and (decl.seed_is_reserved(value) or value in decl.OWN_SEEDS):
            self.problems.append(f"integer constant {value}")


def source_problems(text: str, *, real: bool) -> list[str]:
    checker = SourceChecker()
    checker.visit(ast.parse(text))
    problems = list(checker.problems)
    problems += [f"token {token}" for token in FORBIDDEN_TOKENS if token in text]
    lines = [line for line in text.splitlines() if "EXPLORE_END" in line]
    problems += [f"sealed rule on {line.strip()}" for line in lines if re.search(SEALED_RULE, line)]
    if re.search(r"add_argument\([^)]*(explore|seal)", text, flags=re.IGNORECASE):
        problems.append("an add_argument call names the end")
    if real and len(lines) != 2:
        problems.append(f"EXPLORE_END occurs on {len(lines)} lines")
    return problems


def test_27_the_source() -> None:
    """The module text holds no price, no return statistic, no random draw and no direct file read.

    It does not prove that a price is never reached through another name: test 19 catches that by behaviour.
    """
    bad = [
        "import random\n",
        "from sandbox.xs2_features import _write_new\n",
        "x = panel.close\n",
        "x = np.log(a)\n",
        "def other():\n    y = panel.quote_volume\n",
        'open("f")\n',
        'def other():\n    print("a")\n',
        "z = 20270302\n",
        "z = 20270231\n",
        f"z = {decl.LATER_STUDY_SEEDS[3]}\n",
    ]
    for snippet in bad:
        assert source_problems(snippet, real=False), snippet
    assert source_problems("from sandbox.xs2_features import window_all\nx = panel.days\n", real=False) == []
    text = SOURCE.read_text(encoding="utf-8")
    assert source_problems(text, real=True) == []
    assert "add_argument" in text
    for mutated in (
        text + "\nx = panel.close\n",
        text + "\ny = np.median(a)\n",
        text + "\nz = market.panel.open\n",
    ):
        assert source_problems(mutated, real=True)


def test_28_the_seeds_of_the_test_file() -> None:
    assert len(SEEDS) == 8
    assert [seed - decl.TEST_SEED_FLOOR for seed in SEEDS] == list(range(51, 59))
    for seed in SEEDS:
        assert seed >= decl.TEST_SEED_FLOOR
        assert decl.seed_is_reserved(seed) is False
    tree = ast.parse(THIS_FILE.read_text(encoding="utf-8"))
    inside: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SEEDS" for t in node.targets):
            inside = {id(sub) for sub in ast.walk(node.value)}
    assert inside
    banned = {
        "MODULE_SEED",
        "SIGN_SEED",
        "CALIBRATION_SEED",
        "CALIBRATION_TIMING_SEED",
        "STUDY_TIMING_SEED",
        "VIEW_SEED",
        "TRIAL_SEED",
    }
    low = decl.TEST_SEED_FLOOR - 100  # the thousand-wide block of the test seeds, from its first value
    generators = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and type(node.value) is int and low <= node.value < low + 1000:
            assert id(node) in inside, node.value
        if isinstance(node, ast.Call):
            func = node.func
            if (isinstance(func, ast.Attribute) and func.attr == "default_rng") or (
                isinstance(func, ast.Name) and func.id == "default_rng"
            ):
                generators += 1
                for sub in ast.walk(node):
                    assert not (isinstance(sub, ast.Constant) and isinstance(sub.value, int))
        if isinstance(node, ast.Name):
            assert node.id not in banned
        if isinstance(node, ast.Attribute):
            assert node.attr not in banned
        if isinstance(node, ast.alias):
            assert node.name not in banned
            assert node.asname not in banned
    assert generators >= 1
