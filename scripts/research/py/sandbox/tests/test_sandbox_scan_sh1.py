"""Tests for sandbox.scan_sh1, the scan reader of study SH1 with the centered series of Amendment 6 (build brief 57e1).

SANDBOX, exploration, no claim. Synthetic data only: every bar and funding row lies before 2025-01-01.

The planted world is three coins of seeded 5-minute bars, scored by the study's own code (`sh1_short_holds._real_pass`
and `sh1_scoring`) and written by its own artifact writers, once with the study's costs and funding and once with the
cost of a side and every funding rate set to zero (the run that A6.5 item 1 names). Its panel is asserted from the files
before any series is checked: a coin that opens later than the others, a coin with single missing steps and one whole
UTC day with no bar inside the held span of the baseline, a settlement on a day with no bar, a coin whose drift is
negative, a net-short line, every exit kind in a trial line, an intrabar exit, a trade marked open, and the delay arms.
Every line of both runs is compared with a day-by-day reference written in plain Python loops that calls nothing of
`scan`, `scan_t1` or `scan_sh1`. The two kinds of line that A6.5 cannot hold in SH1 (an entry inside a bar and
overlapping trades) are two refusal tests.

Seeds, all literals of 45,800 to 45,899, none of another module and none of the reserved seeds of SH1:

    45,801 to 45,806  the five seeds of `sh1_declaration` and `CASE_SEED` of the study, replaced by an autouse fixture
    45,810 to 45,812  the walks of the three coins of the planted world
    45,820            the generator of the shift offsets of the planted runs
    45,830            the tiny frame of the tests of `load`
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
import shutil
import time
import types
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from sandbox import EXPLORE_END_MS, runner, scan, scan_sh1, scan_t1, sh1_declaration, sh1_frames, sh1_scoring, t1_cells
from sandbox.bars import DAY_MS
from sandbox.studies import sh1_short_holds as m

STEP = sh1_scoring.STEP_MS
HOUR_MS = 3_600_000
T0 = 1_577_836_800_000  # 2020-01-01 00:00 UTC
N_BARS = 4_000
EIGHT_HOURS = 8 * HOUR_MS
FUNDING_ROWS = 60
COINS3 = ("BTCUSDT", "ETHUSDT", "BNBUSDT")
BASELINE = sh1_declaration.BASELINE_ID
# Four cells with their delay arms. tsm3 with stop and target gives the stop and target kinds, don12 with a trailing
# stop the trail kind, tsm12 with the signal exit the signal kind and a trade marked open, tsm12 with a 3-bar time stop
# the time kind. The entries come in a row, so that the entry cache is dropped as in the study.
CELLS = (
    "sh1-tsm3-s2tp4-5m-f-d0",
    "sh1-don12-tr2-5m-f-d0",
    "sh1-tsm12-sig-5m-f-d0",
    "sh1-tsm12-t3-5m-f-d0",
)
LINES = tuple(line for cell in CELLS for line in (cell, cell[:-1] + "1"))
IDS = (*LINES, BASELINE)
L_ALL = "sh1-tsm3-s2tp4-5m-f-d0"
L_SIGNAL = "sh1-tsm12-sig-5m-f-d0"
# Single bars dropped from the first coin, and the UTC day (counted from T0) dropped whole.
SINGLE_GAPS = (500, 1_200, 2_100, 2_101, 3_300)
GAP_DAY = 6
LATE_BARS = 576  # two days: the third coin opens two days after the others
RUN_ID = "run-sh1-planted"
LOGGED = "sandbox.studies.sh1_short_holds"


def patch_seeds(mp: pytest.MonkeyPatch) -> None:
    """Every reserved seed of the declaration and the study's own `CASE_SEED`, replaced by a seed of the range."""
    mp.setattr(sh1_declaration, "REGISTERED_NULL_SEED", 45_801)
    mp.setattr(sh1_declaration, "SIGN_NULL_SEED", 45_802)
    mp.setattr(sh1_declaration, "SHIFT_VIEW_SEED", 45_803)
    mp.setattr(sh1_declaration, "CAUSAL_CASES_SEED", 45_804)
    mp.setattr(sh1_declaration, "TIMING_SEED", 45_805)
    mp.setattr(m, "CASE_SEED", 45_806)


@pytest.fixture(autouse=True)
def seeds_and_coins_of_the_world(monkeypatch: pytest.MonkeyPatch) -> None:
    """The seeds of the range, and the three coins of the planted world in place of the ten (the reader reads
    `sh1_short_holds.COINS` at call time)."""
    patch_seeds(monkeypatch)
    monkeypatch.setattr(m, "COINS", COINS3)


# 1. The planted world


def planted_frames() -> dict[str, pd.DataFrame]:
    """The bars of the three coins. The first has single missing steps and a whole UTC day with no bar, the second a
    drift of minus 0.1 percent a bar, the third opens two days after the others and holds fewer bars."""
    first = m.walk_frame(45_810, N_BARS).copy()
    times = first["openTime"].to_numpy(dtype=np.int64)
    dropped = (times >= T0 + GAP_DAY * DAY_MS) & (times < T0 + (GAP_DAY + 1) * DAY_MS)
    dropped |= np.isin(np.arange(len(first)), SINGLE_GAPS)
    first = first.loc[~dropped].reset_index(drop=True)
    second = m.walk_frame(45_811, N_BARS).copy()
    factor = np.exp(-0.001 * np.arange(len(second)))
    for column in ("open", "high", "low", "close"):
        second[column] = second[column].to_numpy(dtype=np.float64) * factor
    third = m.walk_frame(45_812, 3_600).copy()
    third["openTime"] = third["openTime"].to_numpy(dtype=np.int64) + LATE_BARS * STEP
    return {"BTCUSDT": first, "ETHUSDT": second, "BNBUSDT": third}


def funding_frame(free: bool, dropped: tuple[int, ...] = ()) -> pd.DataFrame:
    """One settlement every 8 hours from the first bar open, one millisecond late as the pull's rows are, to 20 days.
    The rates vary and are always positive, so that the three settlements of one day add up to a figure. With `free`
    every rate is 0.0 and the rows are kept, so the coverage is unchanged. `dropped` names settlements (by their number
    k) left out, which plants a gap of the funding data."""
    rates = np.array([0.0001 * (1 + k % 4) for k in range(FUNDING_ROWS)], dtype=np.float64)
    frame = pd.DataFrame(
        {
            "time": np.array([T0 + k * EIGHT_HOURS + 1 for k in range(FUNDING_ROWS)], dtype=np.int64),
            "rate": np.zeros(FUNDING_ROWS, dtype=np.float64) if free else rates,
            "intervalHours": np.full(FUNDING_ROWS, 8.0),
        }
    )
    return frame.drop(index=list(dropped)).reset_index(drop=True)


def hand_coin(symbol: str, frame: pd.DataFrame, funding: pd.DataFrame) -> Any:
    reasons = types.MappingProxyType(dict.fromkeys(sh1_frames.REASONS, 0))
    coin_frame = sh1_frames.CoinFrame(
        symbol=symbol,
        frame=frame,
        raw_rows=len(frame),
        cut_rows=0,
        dropped=reasons,
        dropped_rows=0,
        missing_steps=0,
        first_open=int(frame["openTime"].iloc[0]),
        last_open=int(frame["openTime"].iloc[-1]),
    )
    return m.Coin(frame=coin_frame, funding=funding.copy())


# 2. The reference: plain loops, written from the words of the brief, calling nothing of the scan


@dataclass
class RefCoin:
    pbar: float
    drift: float
    bar_days: set[int]
    paid_days: set[int]
    paid: dict[int, float]


@dataclass
class Ref:
    days: np.ndarray
    values: np.ndarray
    free: np.ndarray
    centered: np.ndarray
    coins: dict[str, RefCoin]


def reference_coin(
    frame: pd.DataFrame, funding: pd.DataFrame, rows: list[dict[str, Any]], cost: float, end_pays_exit: bool
) -> tuple[dict[int, list[float]], RefCoin]:
    """One coin: the per-day sums of the net, the drift-free net and the centered term, with the funding booked on the
    UTC day of its settlement.

    w on a bar is the sign of the trade that holds it, from `entryIdx` through `exitIdx - 1`, through `exitIdx` for an
    intrabar or `end` exit. The term of a bar is w times (P_end / P_start - 1) less the side costs of the fills on it.
    """
    times = [int(t) for t in frame["openTime"]]
    opens = [float(x) for x in frame["open"]]
    closes = [float(x) for x in frame["close"]]
    n = len(times)
    log_returns = [math.log(opens[i + 1] / opens[i]) for i in range(n - 1)] + [math.log(closes[-1] / opens[-1])]
    simple = [math.expm1(r) for r in log_returns]
    drift = sum(simple) / n
    w = [0] * n
    term = [0.0] * n
    paid: dict[int, float] = {}
    settlements = [
        ((int(t) + HOUR_MS // 2) // HOUR_MS * HOUR_MS, float(rate))
        for t, rate in zip(funding["time"], funding["rate"], strict=True)
    ]
    for row in rows:
        sign, first, leave = int(row["sign"]), int(row["entryIdx"]), int(row["exitIdx"])
        ended = row["exitKind"] == "end"
        last = leave if (bool(row["intrabar"]) or ended) else leave - 1
        for i in range(first, last + 1):
            w[i] = sign
            start = float(row["entryPrice"]) if i == first else opens[i]
            finish = float(row["exitPrice"]) if i == last else opens[i + 1]
            term[i] += sign * (finish / start - 1.0)
        term[first] -= cost
        if end_pays_exit or not ended:
            term[leave] -= cost
        t_in = times[first]
        t_out = times[leave] + (STEP if ended else 0)
        for settle, rate in settlements:
            if t_in < settle <= t_out:
                day = settle // DAY_MS * DAY_MS
                paid[day] = paid.get(day, 0.0) + sign * rate
    pbar = sum(w) / n
    by_day: dict[int, list[float]] = {}
    for i in range(n):
        acc = by_day.setdefault(times[i] // DAY_MS * DAY_MS, [0.0, 0.0, 0.0])
        acc[0] += term[i]
        acc[1] += term[i] - w[i] * drift
        acc[2] += term[i] - pbar * simple[i]
    bar_days = set(by_day)
    for day, amount in paid.items():
        acc = by_day.setdefault(day, [0.0, 0.0, 0.0])
        acc[0] -= amount
        acc[1] -= amount
        acc[2] -= amount
    return by_day, RefCoin(pbar, drift, bar_days, set(paid), paid)


def reference_line(
    trades: pd.DataFrame, coins: dict[str, Any], costs: dict[str, float], end_pays_exit: bool = False
) -> Ref:
    """The reference series of one line: the sum over the coins of each day's terms, divided by N."""
    maps = []
    details: dict[str, RefCoin] = {}
    for symbol, coin in coins.items():
        rows = trades[trades["symbol"] == symbol].to_dict("records") if len(trades) else []
        by_day, detail = reference_coin(coin.frame.frame, coin.funding, rows, costs[symbol], end_pays_exit)
        maps.append(by_day)
        details[symbol] = detail
    days = sorted(set().union(*[set(one) for one in maps]))
    count = len(coins)
    zero = [0.0, 0.0, 0.0]
    columns = [[sum(one.get(day, zero)[k] for one in maps) / count for day in days] for k in range(3)]
    return Ref(
        np.array(days, dtype=np.int64),
        np.array(columns[0]),
        np.array(columns[1]),
        np.array(columns[2]),
        details,
    )


# 3. Building a world: the study's own writers, one real pass, no draw


@dataclass
class World:
    root: Path
    coins: dict[str, Any]
    market: scan.Market
    config: dict[str, Any]
    trades: pd.DataFrame
    daily: pd.DataFrame
    refs: dict[str, Ref]
    costs: dict[str, float]
    ids: tuple[str, ...]
    free: bool
    cache: dict[str, Any] = field(default_factory=dict)

    @property
    def rows(self) -> dict[str, dict[str, Any]]:
        return {record_id: {"figures": [{"label": "perp", "net": 0.0}]} for record_id in self.ids}

    def reader(self) -> scan_sh1.LineSeries:
        if "reader" not in self.cache:
            self.cache["reader"] = scan_sh1.series_reader(self.root, self.market, self.rows)
        return self.cache["reader"]


def make_config(data: Path) -> dict[str, Any]:
    """A config of the study whose datasets are real folders and files, so that the runner can fingerprint them."""
    paths = {}
    for name, kind in m.DATASET_KINDS.items():
        if kind == "sums":
            (data / name).mkdir(parents=True)
            (data / name / "SHA256SUMS").write_text(f"{name}\n", encoding="utf-8")
            paths[name] = data / name
        else:
            paths[name] = data / f"{name}.json"
            paths[name].write_text("{}\n", encoding="utf-8")
    return {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": sh1_declaration.REGISTERED_NULL_SEED,
        "sign_seed": sh1_declaration.SIGN_NULL_SEED,
        "datasets": [{"id": name, "path": str(paths[name]), "kind": kind} for name, kind in m.DATASET_KINDS.items()],
        "declarationHash": "d" * 64,
    }


def build_world(
    directory: Path,
    *,
    free: bool,
    lines: tuple[str, ...] = LINES,
    row_group_rows: int | None = None,
    dropped: tuple[int, ...] = (),
) -> World:
    """The three coins scored line by line by `_real_pass` and written by the study's writers.

    With `free` the cost of a side of the study is patched to 0.0 and every funding rate is 0.0. The patches are
    undone before the function returns.
    """
    root = directory / "run"
    root.mkdir(parents=True)
    mp = pytest.MonkeyPatch()
    try:
        patch_seeds(mp)
        mp.setattr(m, "COINS", COINS3)
        mp.setattr(m, "TRIAL_LINES", lines)
        mp.setattr(m, "ROW_GROUP_ROWS", row_group_rows)
        if free:
            mp.setattr(m, "cost_of", lambda symbol: 0.0)
        funding = funding_frame(free, dropped)
        coins = {symbol: hand_coin(symbol, frame, funding) for symbol, frame in planted_frames().items()}
        mp.setattr(m, "load_market", lambda paths: coins)
        config = make_config(directory / "data")
        prep = m.prepare(coins)
        basis = m.basis_of(coins)
        offsets = sh1_scoring.shift_offsets(prep.calendar_length, np.random.default_rng(45_820), count=5)
        mark = {b"mark": sh1_scoring.MARKING.encode("utf-8")}
        written = dict.fromkeys(m.ARTIFACT_FILES, 0)
        with (
            pq.ParquetWriter(
                root / m.TRADES_FILE, m.TRADES_SCHEMA.with_metadata(mark), compression=m.PARQUET_COMPRESSION
            ) as trades_writer,
            pq.ParquetWriter(
                root / m.DAILY_FILE, m.DAILY_SCHEMA.with_metadata(mark), compression=m.PARQUET_COMPRESSION
            ) as daily_writer,
        ):
            m._real_pass(prep, basis, offsets, [*lines, BASELINE], trades_writer, daily_writer, written, [], None)
        market = scan_sh1.load(config, {})
        costs = {symbol: float(m.cost_of(symbol)) for symbol in COINS3}
    finally:
        mp.undo()
    ids = (*lines, BASELINE)
    trades = pq.read_table(root / m.TRADES_FILE).to_pandas()
    daily = pq.read_table(root / m.DAILY_FILE).to_pandas()
    refs = {record_id: reference_line(trades[trades["recordId"] == record_id], coins, costs) for record_id in ids}
    return World(root, coins, market, config, trades, daily, refs, costs, ids, free)


@pytest.fixture(scope="module")
def costed(tmp_path_factory: pytest.TempPathFactory) -> World:
    return build_world(tmp_path_factory.mktemp("sh1_scan_costed"), free=False)


@pytest.fixture(scope="module")
def free(tmp_path_factory: pytest.TempPathFactory) -> World:
    return build_world(tmp_path_factory.mktemp("sh1_scan_free"), free=True)


@pytest.fixture(scope="module")
def grouped(tmp_path_factory: pytest.TempPathFactory) -> World:
    """Two lines and the baseline, written with row groups of 50 rows, so that a line spans consecutive groups."""
    return build_world(tmp_path_factory.mktemp("sh1_scan_grouped"), free=False, lines=LINES[:2], row_group_rows=50)


# The settlements 18 to 23 (from 2020-01-07 00:00 to 2020-01-08 16:00 UTC) left out: one gap of kind (a) of Amendment 1
# from 2020-01-07 00:00 UTC (the settlement of 2020-01-06 16:00 plus its 8 hours) to the millisecond before the
# settlement of 2020-01-09 00:00. It meets the last bar of 2020-01-06 (whose close is 2020-01-07 00:00), and the bars of
# 2020-01-07 and 2020-01-08.
GAP_SETTLEMENTS = tuple(range(18, 24))


@pytest.fixture(scope="module")
def gapped(tmp_path_factory: pytest.TempPathFactory) -> World:
    """The costed world with a gap planted in the funding data of every coin."""
    return build_world(tmp_path_factory.mktemp("sh1_scan_gapped"), free=False, dropped=GAP_SETTLEMENTS)


def reference_coverage(world: World, record_id: str) -> tuple[int, int, dict[str, int]]:
    """Held coin-days, uncovered coin-days and uncovered coin-days by kind of one line, in plain loops from the words of
    Amendment 1 (A1.1), calling nothing of the scan.

    A coin-day is held when a bar that a trade holds opens on it. Settlement times are rounded to the hour. With I the
    interval of a row: (a) settlements s1 < s2 more than L apart, L the longer of their intervals, leave [s1 + L, s2)
    uncovered, (b) a first settlement f more than I after the first open B leaves (B, f - I], (c) a last close C at
    least I after the last settlement s leaves [s + I, C]. A held bar is uncovered when its (open, close] meets a gap.
    """
    trades = world.trades[world.trades["recordId"] == record_id]
    held_total = 0
    uncovered_total = 0
    by_kind = {"a": 0, "b": 0, "c": 0}
    for symbol, coin in world.coins.items():
        times = [int(x) for x in coin.frame.frame["openTime"]]
        settle = [(int(x) + HOUR_MS // 2) // HOUR_MS * HOUR_MS for x in coin.funding["time"]]
        every = [int(float(h) * HOUR_MS) for h in coin.funding["intervalHours"]]
        first_open, last_close = times[0], times[-1] + STEP
        gaps: list[tuple[str, int, int]] = []
        if settle and settle[0] - first_open > every[0]:
            gaps.append(("b", first_open + 1, settle[0] - every[0]))
        for i in range(1, len(settle)):
            longer = max(every[i - 1], every[i])
            if settle[i] - settle[i - 1] > longer:
                gaps.append(("a", settle[i - 1] + longer, settle[i] - 1))
        if settle and last_close - settle[-1] >= every[-1]:
            gaps.append(("c", settle[-1] + every[-1], last_close))
        held_bars: set[int] = set()
        for row in trades[trades["symbol"] == symbol].to_dict("records"):
            ended = row["exitKind"] == "end"
            last = int(row["exitIdx"]) if (bool(row["intrabar"]) or ended) else int(row["exitIdx"]) - 1
            held_bars.update(range(int(row["entryIdx"]), last + 1))
        held_days = {times[i] // DAY_MS * DAY_MS for i in held_bars}
        uncovered: dict[str, set[int]] = {"a": set(), "b": set(), "c": set()}
        for i in held_bars:
            for kind, low, high in gaps:
                if max(times[i] + 1, low) <= min(times[i] + STEP, high):
                    uncovered[kind].add(times[i] // DAY_MS * DAY_MS)
        held_total += len(held_days)
        uncovered_total += len(set().union(*uncovered.values()))
        for kind, days in uncovered.items():
            by_kind[kind] += len(days)
    return held_total, uncovered_total, by_kind


def assert_panel(world: World) -> None:
    """Every kind of line that Amendment 6, A6.5 item 1 names (the two that SH1 cannot hold are refusal tests below),
    asserted from the files of the run and the reference, before any series is checked."""
    base = world.daily[world.daily["recordId"] == BASELINE]
    trial = world.trades[world.trades["recordId"] != BASELINE]
    # A coin whose first open is later than the others'.
    first_day = {symbol: int(base[base["symbol"] == symbol]["day"].min()) for symbol in COINS3}
    assert first_day["BNBUSDT"] > first_day["BTCUSDT"] and first_day["BNBUSDT"] > first_day["ETHUSDT"]
    # Missing steps, among them one whole UTC day with no bar inside the held span of the baseline.
    days = sorted(int(d) for d in base[base["symbol"] == "BTCUSDT"]["day"])
    holes = [a + DAY_MS for a, b in zip(days, days[1:], strict=False) if b - a > DAY_MS]
    assert holes and holes[0] == T0 + GAP_DAY * DAY_MS
    held = world.trades[(world.trades["recordId"] == BASELINE) & (world.trades["symbol"] == "BTCUSDT")].iloc[0]
    assert int(held["entryTime"]) < holes[0] and int(held["exitTime"]) > holes[0] + DAY_MS
    steps = (int(held["exitTime"]) - int(held["entryTime"])) // STEP
    assert steps - int(base[base["symbol"] == "BTCUSDT"]["bars"].sum()) > DAY_MS // STEP
    # Every kind of exit in a trial line, an intrabar exit and a trade marked open.
    assert set(trial["exitKind"]) >= set(t1_cells.EXIT_KINDS)
    assert bool(trial["intrabar"].any()) and bool(trial["markedOpen"].any())
    # A net-short line and coin, a coin whose drift is below 0, a settlement day that is no bar day of the coin.
    details = [world.refs[record_id].coins[symbol] for record_id in world.ids for symbol in COINS3]
    assert any(detail.pbar < 0 for detail in details)
    assert any(detail.drift < 0 for detail in details)
    assert any(detail.paid_days - detail.bar_days for detail in details)
    assert world.refs[BASELINE].coins["BTCUSDT"].paid_days - world.refs[BASELINE].coins["BTCUSDT"].bar_days == {
        holes[0]
    }


@pytest.fixture(scope="module", params=["costed", "free"])
def planted(request: pytest.FixtureRequest, costed: World, free: World) -> World:
    """Each planted run, with its panel asserted from the files before any test reads a series of it."""
    world = costed if request.param == "costed" else free
    assert_panel(world)
    return world


def close_to(left: np.ndarray, right: np.ndarray, tolerance: float = 1e-12) -> bool:
    return len(left) == len(right) and bool(np.all(np.abs(np.asarray(left) - np.asarray(right)) <= tolerance))


def assert_line(world: World, record_id: str) -> scan.SeriesBuild:
    """One line of the world: the series is the reference's, the identity holds, the day list is the one it was formed
    on, plain int64, and a covered line has a series."""
    series = world.reader()(record_id, "5m")
    ref = world.refs[record_id]
    assert np.array_equal(series.days, ref.days)
    assert close_to(series.values, ref.values)
    assert close_to(series.drift_free, ref.free)
    assert series.centered is not None and close_to(series.centered, ref.centered)
    assert abs(float(np.mean(series.centered)) - float(np.mean(series.drift_free))) <= 1e-12
    assert series.centered_days is series.days
    assert type(series.days) is np.ndarray and series.days.dtype == np.int64
    assert series.coins == tuple(sorted(COINS3))
    held, uncovered, by_kind = reference_coverage(world, record_id)
    assert series.held_coin_days == held > 0
    assert series.uncovered_coin_days == uncovered == 0 and series.uncovered_by_kind == by_kind
    assert series.has_series
    return series


# 4. The planted runs of A6.5 item 1


def test_the_planted_panel_holds_every_kind_the_amendment_names(planted: World) -> None:
    assert_panel(planted)
    assert (planted.root / m.TRADES_FILE).is_file() and (planted.root / m.DAILY_FILE).is_file()
    assert set(planted.ids) == set(IDS) and planted.free == (planted.costs["BTCUSDT"] == 0.0)


@pytest.mark.parametrize("record_id", IDS)
def test_every_line_meets_the_identity_the_reference_and_the_day_list(planted: World, record_id: str) -> None:
    assert_line(planted, record_id)


def test_a_line_that_spans_consecutive_row_groups_gives_the_same_series(grouped: World) -> None:
    groups = pq.ParquetFile(grouped.root / m.TRADES_FILE).metadata.num_row_groups
    assert groups > len(grouped.ids)
    for record_id in grouped.ids:
        assert_line(grouped, record_id)


def test_the_scan_checks_the_identity_of_every_planted_cell(
    costed: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_root, spec, pick = write_run(costed, tmp_path)
    monkeypatch.setattr(m, "load_market", lambda paths: costed.coins)

    opened = scan._open_run(out_root, spec, pick)
    calls: list[str] = []

    def counted(record_id: str, timeframe: str) -> scan.SeriesBuild:
        calls.append(record_id)
        return opened.series_of(record_id, timeframe)

    scan.check_identity(spec, dataclasses.replace(opened, series_of=counted), set(), [])

    assert sorted(calls) == sorted(CELLS)
    for cell in CELLS:
        assert opened.series_of(cell, "5m").has_series
        assert opened.series_of(cell, "5m").centered is not None


@pytest.mark.parametrize("record_id", IDS)
def test_a_gap_of_the_funding_data_counts_the_held_coin_days_it_meets(gapped: World, record_id: str) -> None:
    series = gapped.reader()(record_id, "5m")
    held, uncovered, by_kind = reference_coverage(gapped, record_id)

    assert series.held_coin_days == held > 0
    assert series.uncovered_coin_days == uncovered
    assert series.uncovered_by_kind == by_kind
    assert by_kind["b"] == by_kind["c"] == 0 and by_kind["a"] == uncovered
    if record_id == BASELINE:
        # By hand: the baseline holds every bar. The first coin has no bar on 2020-01-07 (the dropped day), so it is
        # uncovered on 2020-01-06 and 2020-01-08, and the two other coins on 2020-01-06, 2020-01-07 and 2020-01-08.
        assert uncovered == 2 + 3 + 3
    # The series itself is still the reference's: a gap of the funding data changes the coverage and no figure.
    ref = gapped.refs[record_id]
    assert np.array_equal(series.days, ref.days) and close_to(series.values, ref.values)
    assert series.centered is not None and close_to(series.centered, ref.centered)


def test_a_trade_marked_open_pays_its_entry_side_only_in_a_trial_line_and_in_the_baseline(costed: World) -> None:
    for record_id in (L_SIGNAL, BASELINE):
        rows = costed.trades[costed.trades["recordId"] == record_id]
        assert (rows["exitKind"] == "end").any() and bool(rows["markedOpen"].any())
        series = costed.reader()(record_id, "5m")
        assert close_to(series.values, costed.refs[record_id].values)
        with_exit = reference_line(rows, costed.coins, costed.costs, end_pays_exit=True)
        assert not close_to(series.values, with_exit.values, 1e-6)


def test_a_settlement_on_a_day_with_no_bar_is_booked_on_that_day(
    costed: World, free: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = T0 + GAP_DAY * DAY_MS
    real = scan.centered_series
    for world, charged in ((costed, True), (free, False)):
        captured: dict[str, Any] = {}

        def spy(days: np.ndarray, coins: Any, n_coins: int, captured: Any = captured) -> np.ndarray:
            captured["coins"] = coins
            return real(days, coins, n_coins)

        monkeypatch.setattr(scan, "centered_series", spy)
        series = scan_sh1.series_reader(world.root, world.market, world.rows)(BASELINE, "5m")
        terms = captured["coins"]["BTCUSDT"]
        at = int(np.searchsorted(terms.days, day))
        assert int(terms.days[at]) == day and day in series.days
        assert terms.simple[at] == 0.0 and terms.pbar == 1.0
        assert terms.net[at] == pytest.approx(-0.0008 if charged else 0.0, abs=1e-15)
        day_at = int(np.searchsorted(series.days, day))
        others = captured["coins"]
        total = sum(t.net[int(np.searchsorted(t.days, day))] for t in others.values())
        assert series.values[day_at] * 3 == pytest.approx(total, abs=1e-12)
        centered = sum(
            t.net[int(np.searchsorted(t.days, day))] - t.pbar * t.simple[int(np.searchsorted(t.days, day))]
            for t in others.values()
        )
        assert series.centered[day_at] * 3 == pytest.approx(centered, abs=1e-12)


# 5. Rechecks refuse tampering


def rewrite(path: Path, edit: Callable[[str, pa.Table], pa.Table], schema: pa.Schema | None = None) -> None:
    """Rewrite a parquet file row group by row group, each group passed through `edit(record id, table)`."""
    source = pq.ParquetFile(path)
    groups = [source.read_row_group(g) for g in range(source.metadata.num_row_groups)]
    ids = [str(table.column("recordId")[0].as_py()) for table in groups]
    edited = [edit(record_id, table) for record_id, table in zip(ids, groups, strict=True)]
    path.unlink()
    with pq.ParquetWriter(path, schema or edited[0].schema, compression=m.PARQUET_COMPRESSION) as writer:
        for table in edited:
            writer.write_table(table)


def set_value(table: pa.Table, column: str, row: int, change: Callable[[Any], Any]) -> pa.Table:
    field_ = table.schema.field(column)
    values = table.column(column).to_numpy(zero_copy_only=False).copy()
    values[row] = change(values[row])
    return table.set_column(table.schema.get_field_index(column), field_, pa.array(values, type=field_.type))


def tampered(world: World, tmp_path: Path, file: str, edit: Callable[[str, pa.Table], pa.Table]) -> scan_sh1.LineSeries:
    target = tmp_path / "artifacts"
    shutil.copytree(world.root, target)
    rewrite(target / file, edit)
    return scan_sh1.series_reader(target, world.market, world.rows)


def edit_one(record_id: str, change: Callable[[pa.Table], pa.Table]) -> Callable[[str, pa.Table], pa.Table]:
    return lambda found, table: change(table) if found == record_id else table


def first_trade(world: World, record_id: str, kind: str | None = None) -> tuple[str, int]:
    """The coin and the row (in its line's group) of the first trade of the line, of the exit kind if one is given."""
    rows = world.trades[world.trades["recordId"] == record_id].reset_index(drop=True)
    for position, row in rows.iterrows():
        if kind is None or row["exitKind"] == kind:
            return str(row["symbol"]), int(position)
    raise AssertionError(f"{record_id} holds no trade of the kind {kind}")


def no_figure(message: str, *names: str) -> None:
    """The error is one line that starts as the reconstruction's do, and holds no digit once the names are removed."""
    assert message.startswith("reconstruction: ") and "\n" not in message
    for name in names:
        message = message.replace(name, "")
    assert not re.search(r"\d", message), message


TRADE_EDITS = {
    "gross": ("gross", lambda v: v + 1e-3, "a gross is not the log return of its prices"),
    "net": ("net", lambda v: v + 1e-3, "a net is not the gross less the cost of its fills"),
    "year": ("year", lambda v: v + 1, "a year is not the calendar year of its entry"),
    "fundingPaid": ("fundingPaid", lambda v: v + 0.01, "a fundingPaid is not what the settlements of the pull give"),
    "fundingNaN": ("fundingPaid", lambda v: np.nan, "a fundingPaid is not a finite number"),
    "entryTime": ("entryTime", lambda v: v + HOUR_MS, "an entryTime is not the open of its entry bar"),
    "exitTime": ("exitTime", lambda v: v + HOUR_MS, "an exitTime is not the open of its exit bar"),
    "entryPrice": ("entryPrice", lambda v: v * 1.001, "an entryPrice is not the open of its entry bar"),
}


@pytest.mark.parametrize("name", sorted(TRADE_EDITS))
def test_a_changed_field_of_a_trade_makes_the_reader_refuse_naming_the_line_and_the_coin(
    costed: World, tmp_path: Path, name: str
) -> None:
    column, change, message = TRADE_EDITS[name]
    symbol, row = first_trade(costed, L_ALL)
    series = tampered(
        costed, tmp_path, m.TRADES_FILE, edit_one(L_ALL, lambda table: set_value(table, column, row, change))
    )

    with pytest.raises(scan.ScanError, match=re.escape(message)) as caught:
        series(L_ALL, "5m")

    no_figure(str(caught.value), f"{L_ALL} {symbol}")
    assert f"{L_ALL} {symbol}" in str(caught.value)


def test_a_signal_exit_that_names_another_signal_bar_is_refused(costed: World, tmp_path: Path) -> None:
    symbol, row = first_trade(costed, L_SIGNAL, "signal")
    series = tampered(
        costed,
        tmp_path,
        m.TRADES_FILE,
        edit_one(L_SIGNAL, lambda t: set_value(t, "exitSignalIdx", row, lambda v: v + 1)),
    )

    with pytest.raises(scan.ScanError, match="exitSignalIdx does not name the signal bar") as caught:
        series(L_SIGNAL, "5m")

    no_figure(str(caught.value), f"{L_SIGNAL} {symbol}")


def blocks_of(table: pa.Table) -> list[tuple[int, int]]:
    """(start, length) of each run of one coin in a table."""
    symbols = table.column("symbol").to_pylist()
    out: list[tuple[int, int]] = []
    for i, symbol in enumerate(symbols):
        if i and symbol == symbols[i - 1]:
            out[-1] = (out[-1][0], out[-1][1] + 1)
        else:
            out.append((i, 1))
    return out


def reversed_blocks(table: pa.Table) -> pa.Table:
    return pa.concat_tables([table.slice(start, length) for start, length in reversed(blocks_of(table))])


def interleaved(table: pa.Table) -> pa.Table:
    """The second row of the first coin swapped with the first row of the second coin."""
    (_, first_length), (second_start, _) = blocks_of(table)[:2]
    assert first_length >= 3
    order = list(range(table.num_rows))
    order[1], order[second_start] = order[second_start], order[1]
    return table.take(pa.array(order))


@pytest.mark.parametrize("file", [m.TRADES_FILE, m.DAILY_FILE])
def test_coins_out_of_the_order_of_the_study_or_not_in_one_block_make_the_reader_refuse(
    costed: World, tmp_path: Path, file: str
) -> None:
    series = tampered(costed, tmp_path, file, edit_one(L_ALL, reversed_blocks))
    with pytest.raises(
        scan.ScanError, match=f"the coins of {re.escape(file)} are not in the order of the study"
    ) as caught:
        series(L_ALL, "5m")
    no_figure(str(caught.value), L_ALL, file)
    assert L_ALL in str(caught.value) and file in str(caught.value)

    series = tampered(costed, tmp_path / "second", file, edit_one(L_ALL, interleaved))
    with pytest.raises(scan.ScanError, match=f"a coin of {re.escape(file)} is not in one block of rows") as caught:
        series(L_ALL, "5m")
    no_figure(str(caught.value), L_ALL, file)


def test_an_extra_column_a_missing_column_a_weight_column_or_another_type_make_the_reader_refuse_naming_the_file(
    costed: World, tmp_path: Path
) -> None:
    def with_column(name: str) -> Callable[[str, pa.Table], pa.Table]:
        return lambda found, table: table.append_column(name, pa.array(np.zeros(table.num_rows)))

    def without_column(name: str) -> Callable[[str, pa.Table], pa.Table]:
        return lambda found, table: table.drop_columns([name])

    def as_float(name: str) -> Callable[[str, pa.Table], pa.Table]:
        """The column cast to float64, its first value raised by 0.9: a `sign` of 1.9 must never be read as 1."""

        def edit(found: str, table: pa.Table) -> pa.Table:
            values = table.column(name).to_numpy().astype(np.float64)
            values[0] += 0.9
            index = table.schema.get_field_index(name)
            return table.set_column(index, pa.field(name, pa.float64()), pa.array(values))

        return edit

    cases = (
        (with_column("extra"), m.TRADES_FILE, "trades.parquet holds other columns than the schema of the study"),
        (without_column("fundingPaid"), m.TRADES_FILE, "trades.parquet holds other columns than the schema"),
        (with_column("extra"), m.DAILY_FILE, "daily.parquet holds other columns than the schema of the study"),
        (without_column("longNet"), m.DAILY_FILE, "daily.parquet holds other columns than the schema of the study"),
        (with_column("weight"), m.TRADES_FILE, "trades.parquet holds a weight column"),
        (as_float("sign"), m.TRADES_FILE, "trades.parquet holds other column types than the schema of the study"),
        (as_float("bars"), m.DAILY_FILE, "daily.parquet holds other column types than the schema of the study"),
    )
    for number, (edit, file, message) in enumerate(cases):
        target = tmp_path / f"case{number}"
        shutil.copytree(costed.root, target)
        path = target / file
        probe = edit("", pq.read_table(path).slice(0, 1))
        rewrite(path, edit, probe.schema)

        with pytest.raises(scan.ScanError, match=re.escape(message)) as caught:
            scan_sh1.series_reader(target, costed.market, costed.rows)

        no_figure(str(caught.value), file)


@pytest.mark.parametrize(
    ("file", "column"), [(m.TRADES_FILE, "entryIdx"), (m.TRADES_FILE, "sign"), (m.DAILY_FILE, "day")]
)
def test_an_empty_value_in_a_column_that_is_not_a_float_is_refused_naming_the_line_and_the_column(
    costed: World, tmp_path: Path, file: str, column: str
) -> None:
    def emptied(table: pa.Table) -> pa.Table:
        values = table.column(column).to_pylist()
        values[0] = None
        index = table.schema.get_field_index(column)
        return table.set_column(
            index, table.schema.field(column), pa.array(values, type=table.schema.field(column).type)
        )

    series = tampered(costed, tmp_path, file, edit_one(L_ALL, emptied))

    with pytest.raises(
        scan.ScanError, match=f"{re.escape(file)} holds an empty value in its column {column}"
    ) as caught:
        series(L_ALL, "5m")

    no_figure(str(caught.value), L_ALL, file)


def test_a_baseline_trade_that_is_not_one_long_trade_to_the_last_close_is_refused(
    costed: World, tmp_path: Path
) -> None:
    symbol, row = first_trade(costed, BASELINE)
    series = tampered(
        costed, tmp_path, m.TRADES_FILE, edit_one(BASELINE, lambda t: set_value(t, "exitIdx", row, lambda v: v - 1))
    )

    with pytest.raises(scan.ScanError, match="the baseline trade is not the one long trade") as caught:
        series(BASELINE, "5m")

    no_figure(str(caught.value), f"{BASELINE} {symbol}")
    assert f"{BASELINE} {symbol}" in str(caught.value)


def test_a_changed_daily_figure_makes_the_reader_refuse_naming_the_column(costed: World, tmp_path: Path) -> None:
    for column in ("bars", "gross", "cost", "net", "longNet", "shortNet"):
        series = tampered(
            costed,
            tmp_path / column,
            m.DAILY_FILE,
            edit_one(
                L_ALL, lambda t, column=column: set_value(t, column, 3, lambda v: v + (1 if column == "bars" else 1e-6))
            ),
        )
        with pytest.raises(
            scan.ScanError, match=rf"the daily {column} is not what the trades and the bars rebuild"
        ) as caught:
            series(L_ALL, "5m")
        no_figure(str(caught.value), f"{L_ALL} BTCUSDT")


def test_the_days_of_daily_that_are_not_the_days_of_the_bars_are_refused(costed: World, tmp_path: Path) -> None:
    series = tampered(
        costed, tmp_path, m.DAILY_FILE, edit_one(L_ALL, lambda t: set_value(t, "day", 3, lambda v: v + DAY_MS))
    )

    with pytest.raises(scan.ScanError, match="the days of daily.parquet are not the days of the bars"):
        series(L_ALL, "5m")


def test_an_entry_price_off_the_open_and_two_overlapping_trades_are_refused_naming_the_line_and_the_coin(
    costed: World, tmp_path: Path
) -> None:
    symbol, row = first_trade(costed, L_ALL)
    where = f"{L_ALL} {symbol}"
    series = tampered(
        costed, tmp_path, m.TRADES_FILE, edit_one(L_ALL, lambda t: set_value(t, "entryPrice", row, lambda v: v * 1.01))
    )
    with pytest.raises(scan.ScanError, match="an entryPrice is not the open of its entry bar") as caught:
        series(L_ALL, "5m")
    no_figure(str(caught.value), where)
    assert where in str(caught.value)

    rows = costed.trades[(costed.trades["recordId"] == L_ALL) & (costed.trades["symbol"] == symbol)]
    later = int(rows["entryIdx"].iloc[1])
    series = tampered(
        costed,
        tmp_path / "second",
        m.TRADES_FILE,
        edit_one(L_ALL, lambda t: set_value(t, "exitIdx", row, lambda v: later + 1)),
    )
    with pytest.raises(scan.ScanError) as caught:
        series(L_ALL, "5m")
    no_figure(str(caught.value), where)
    assert where in str(caught.value)


def test_returns_whose_mean_is_not_the_drift_of_the_coin_are_refused(
    costed: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = scan_t1._bars_of

    def altered(frame: pd.DataFrame, step: int) -> Any:
        bars = real(frame, step)
        return dataclasses.replace(bars, drift=bars.drift + 1e-6)

    monkeypatch.setattr(scan_t1, "_bars_of", altered)
    series = scan_sh1.series_reader(costed.root, costed.market, costed.rows)

    with pytest.raises(scan.ScanError, match="the bar returns do not give the drift of the coin") as caught:
        series(L_ALL, "5m")

    first_coin = sorted(COINS3)[0]  # the reader walks the coins in sorted order and forms the bars of each first
    no_figure(str(caught.value), f"{L_ALL} {first_coin}")
    assert f"{L_ALL} {first_coin}" in str(caught.value)


def test_a_line_that_is_not_a_cell_or_the_baseline_a_wrong_timeframe_and_other_coins_are_refused(
    costed: World,
) -> None:
    series = costed.reader()
    with pytest.raises(scan.ScanError, match="the scan reads no series of sh1-nothing"):
        series("sh1-nothing", "5m")
    with pytest.raises(scan.ScanError, match="has no series on the timeframe 1h"):
        series(L_ALL, "1h")
    with pytest.raises(scan.ScanError, match="daily.parquet holds no row of"):
        series("sh1-tb1c-t1-5m-f-d0", "5m")
    short = scan.Market(
        bars={"5m": {s: f for s, f in costed.market.bars["5m"].items() if s != "BTCUSDT"}},
        costs=costed.market.costs,
        funding={s: f for s, f in costed.market.funding.items() if s != "BTCUSDT"},
        hour_span=costed.market.hour_span,
    )
    with pytest.raises(scan.ScanError, match="the coins of .* are not the coins of the reloaded market"):
        scan_sh1.series_reader(costed.root, short, costed.rows)(L_ALL, "5m")


def test_the_series_of_a_line_is_built_once(costed: World, monkeypatch: pytest.MonkeyPatch) -> None:
    series = scan_sh1.series_reader(costed.root, costed.market, costed.rows)
    first = series(L_ALL, "5m")
    monkeypatch.setattr(scan, "centered_series", lambda *args: pytest.fail("the series was formed twice"))

    assert series(L_ALL, "5m") is first


def test_a_line_with_a_figure_and_no_daily_rows_and_the_reverse_are_refused(costed: World) -> None:
    rows = {k: v for k, v in costed.rows.items() if k != IDS[0]}
    with pytest.raises(scan.ScanError, match="gives no figure, and none for 0"):
        scan_sh1.series_reader(costed.root, costed.market, rows)
    with pytest.raises(scan.ScanError, match="and none for 1 line"):
        scan_sh1.series_reader(costed.root, costed.market, {**costed.rows, "sh1-tb1c-t1-5m-f-d0": costed.rows[IDS[0]]})


# 6. The run folder: artifacts, config, load, judged rows


def write_run(world: World, tmp_path: Path) -> tuple[Path, scan.StudySpec, scan.RunPick]:
    """The run folder of a planted world as the scan reads it: `result.json`, the config file and the two artifacts,
    the run's rows in memory, and a covered study entry whose reader is `sandbox.scan_sh1`."""
    out_root = tmp_path / "out"
    run_dir = out_root / "runs" / LOGGED / RUN_ID
    shutil.copytree(world.root, run_dir)
    fingerprints = runner.fingerprint(world.config["datasets"])
    config_hash = runner.config_hash(world.config)
    rows = [
        {
            "recordId": record_id,
            "runId": RUN_ID,
            "study": LOGGED,
            "status": "ok",
            "kind": "control" if record_id == BASELINE else "trial",
            "commit": "c" * 40,
            "configHash": config_hash,
            "datasets": fingerprints,
            "figures": [{"label": "perp", "net": 0.0, "p": 0.5, "extra": {"pSign": 0.5}}],
        }
        for record_id in world.ids
    ]
    (run_dir / scan_t1.CONFIG_FILE).write_text(json.dumps(world.config), encoding="utf-8")
    artifacts = [{"path": name, "sha256": m.file_sha256(run_dir / name)} for name in m.ARTIFACT_FILES]
    (run_dir / scan.RESULT_FILE).write_text(
        json.dumps({"runId": RUN_ID, "rows": rows, "artifacts": artifacts}), encoding="utf-8"
    )
    cells = tuple(scan.CellSpec(cell, "fam", 1, "5m", cell[:-1] + "1", BASELINE) for cell in CELLS if cell in world.ids)
    spec = scan.StudySpec(
        name="sh1_planted",
        logged_name=LOGGED,
        planned_cells=len(world.ids),
        fitted=False,
        fitted_keys=(),
        eras=("perp",),
        timeframes=("5m",),
        cells=cells,
        config_of=scan_sh1.config_of,
        load=scan_sh1.load,
        reader="sandbox.scan_sh1",
        centered=True,
    )
    assert len(spec.charged_ids) == spec.planned_cells
    return out_root, spec, scan.RunPick(RUN_ID, tuple(rows), len(rows), frozenset(world.ids))


def test_verify_artifacts_agrees_with_the_scan_and_adds_the_schema_and_weight_refusals(
    costed: World, tmp_path: Path
) -> None:
    out_root, spec, pick = write_run(costed, tmp_path)
    run_dir = out_root / "runs" / LOGGED / RUN_ID

    checked = scan_sh1.verify_artifacts(run_dir, pick)

    assert checked == scan.verify_artifacts(run_dir, pick)
    assert [entry["path"] for entry in checked] == list(m.ARTIFACT_FILES)

    payload = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    (run_dir / scan.RESULT_FILE).write_text(
        json.dumps({**payload, "artifacts": payload["artifacts"][:1]}), encoding="utf-8"
    )
    with pytest.raises(scan.ScanError, match="lists no artifact daily.parquet"):
        scan_sh1.verify_artifacts(run_dir, pick)

    (run_dir / scan.RESULT_FILE).write_text(json.dumps({**payload, "runId": "other"}), encoding="utf-8")
    with pytest.raises(scan.ScanError, match="disagrees with the rows of run"):
        scan_sh1.verify_artifacts(run_dir, pick)

    with open(run_dir / m.DAILY_FILE, "ab") as handle:
        handle.write(b"x")
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(scan.ScanError, match="does not match its hash"):
        scan_sh1.verify_artifacts(run_dir, pick)


def test_verify_artifacts_refuses_a_weight_column_and_other_columns_whose_hash_is_listed(
    costed: World, tmp_path: Path
) -> None:
    def sign_as_float(found: str, table: pa.Table) -> pa.Table:
        values = table.column("sign").to_numpy().astype(np.float64)
        values[0] += 0.9
        index = table.schema.get_field_index("sign")
        return table.set_column(index, pa.field("sign", pa.float64()), pa.array(values))

    for number, (name, message) in enumerate(
        (
            ("weight", "holds a weight column"),
            ("extra", "holds other columns than the schema of the study"),
            ("sign", "holds other column types than the schema of the study"),
        )
    ):
        out_root, spec, pick = write_run(costed, tmp_path / f"case{number}")
        run_dir = out_root / "runs" / LOGGED / RUN_ID
        trades_schema = pq.read_table(run_dir / m.TRADES_FILE).schema
        if name == "sign":
            index = trades_schema.get_field_index("sign")
            rewrite(run_dir / m.TRADES_FILE, sign_as_float, trades_schema.set(index, pa.field("sign", pa.float64())))
        else:
            rewrite(
                run_dir / m.TRADES_FILE,
                lambda found, table, name=name: table.append_column(name, pa.array(np.ones(table.num_rows))),
                trades_schema.append(pa.field(name, pa.float64())),
            )
        payload = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
        payload["artifacts"] = [{"path": item, "sha256": m.file_sha256(run_dir / item)} for item in m.ARTIFACT_FILES]
        (run_dir / scan.RESULT_FILE).write_text(json.dumps(payload), encoding="utf-8")

        with pytest.raises(scan.ScanError, match=message):
            scan_sh1.verify_artifacts(run_dir, pick)


def test_judged_rows_keep_a_figure_keep_a_cell_with_none_and_drop_an_arm_or_the_baseline_with_none() -> None:
    figure = {"label": "perp", "net": 0.1, "p": 0.5, "extra": {"pSign": 0.2}}
    empty = {"label": "perp", "net": None, "p": None, "extra": {}}
    other = {"label": "spot", "net": 0.3}
    up = sh1_declaration.cell_id("tsm3", "t1", 0)
    down = sh1_declaration.cell_id("tb12f", "s2t40", 0)
    rows = {
        up: {"kind": "trial", "figures": [figure, other]},
        down: {"kind": "trial", "figures": [empty]},
        sh1_declaration.cell_id("tsm3", "t1", 1): {"kind": "trial", "figures": [figure]},
        sh1_declaration.cell_id("tb12f", "s2t40", 1): {"kind": "trial", "figures": [empty]},
        BASELINE: {"kind": "control", "figures": [{"label": "perp", "net": 0.0}]},
        "sh1-other-baseline": {"kind": "control", "figures": [empty]},
        "not-a-cell": {"kind": "trial", "figures": [other]},
    }

    judged = scan_sh1.judged_rows(rows)

    assert judged[up]["figures"] == [figure] and judged[up]["kind"] == "trial"
    assert judged[down]["figures"] == []
    assert judged[sh1_declaration.cell_id("tsm3", "t1", 1)]["figures"] == [figure]
    assert sh1_declaration.cell_id("tb12f", "s2t40", 1) not in judged
    assert judged[BASELINE]["figures"] == [{"label": "perp", "net": 0.0}]
    assert "sh1-other-baseline" not in judged and "not-a-cell" not in judged
    assert rows[up]["figures"] == [figure, other]


def test_a_cell_with_no_figure_is_kept_for_all_143_cells_whatever_flow_run_is(monkeypatch: pytest.MonkeyPatch) -> None:
    cells = [sh1_declaration.cell_id(e, x, 0) for e in sh1_declaration.ENTRIES for x in sh1_declaration.EXITS]
    monkeypatch.setattr(m, "FLOW_RUN", False)
    monkeypatch.setattr(m, "TRIAL_LINES", sh1_declaration.lines(False))

    judged = scan_sh1.judged_rows({cell: {"kind": "trial", "figures": []} for cell in cells})

    assert len(cells) == len(set(cells)) == 143 and set(judged) == set(cells)
    assert all(row["figures"] == [] for row in judged.values())


def test_the_config_comes_from_config_json_in_the_run_folder(tmp_path: Path) -> None:
    with pytest.raises(scan.ScanError, match="prints no config"):
        scan_sh1.config_of(tmp_path)
    (tmp_path / "config.json").write_text('{"seed": 1}', encoding="utf-8")
    assert scan_sh1.config_of(tmp_path) == {"seed": 1}
    (tmp_path / "config.json").write_text("[1]", encoding="utf-8")
    with pytest.raises(scan.ScanError, match="is not a JSON object"):
        scan_sh1.config_of(tmp_path)


def test_load_gives_the_treated_bars_the_cost_the_funding_and_the_span_of_the_five_minute_frames(
    costed: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(m, "load_market", lambda paths: costed.coins)

    market = scan_sh1.load(costed.config, {})

    assert list(market.bars) == ["5m"] and list(market.bars["5m"]) == list(COINS3)
    for symbol, coin in costed.coins.items():
        assert market.bars["5m"][symbol] is coin.frame.frame
        assert market.costs["5m"][symbol] == m.cost_of(symbol)
        assert market.funding[symbol] is coin.funding
        assert market.hour_span[symbol] == (int(coin.frame.first_open), int(coin.frame.last_open) + STEP)


def test_load_refuses_a_config_the_study_refuses_a_market_it_cannot_load_and_data_at_the_end_of_exploration(
    costed: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(m, "load_market", lambda paths: costed.coins)
    with pytest.raises(scan.ScanError, match="is refused by the study"):
        scan_sh1.load({k: v for k, v in costed.config.items() if k != "seed"}, {})

    def broken(paths: Any) -> Any:
        raise sh1_frames.FramesError("the bars of the coin cannot be loaded from the pull")

    monkeypatch.setattr(m, "load_market", broken)
    with pytest.raises(scan.ScanError, match="the SH1 market cannot be reloaded: FramesError"):
        scan_sh1.load(costed.config, {})

    tiny = m.walk_frame(45_830, 300).copy()
    tiny["openTime"] = tiny["openTime"].to_numpy(dtype=np.int64) + (EXPLORE_END_MS - int(tiny["openTime"].iloc[-1]))
    late = {**costed.coins, "BTCUSDT": hand_coin("BTCUSDT", tiny, funding_frame(False))}
    monkeypatch.setattr(m, "load_market", lambda paths: late)
    with pytest.raises(scan.ScanError, match="bars of BTCUSDT close after the end of exploration"):
        scan_sh1.load(costed.config, {})

    rows = funding_frame(False)
    rows.loc[len(rows) - 1, "time"] = EXPLORE_END_MS
    funded = {**costed.coins, "ETHUSDT": hand_coin("ETHUSDT", costed.coins["ETHUSDT"].frame.frame, rows)}
    monkeypatch.setattr(m, "load_market", lambda paths: funded)
    with pytest.raises(scan.ScanError, match="funding of ETHUSDT holds a row at or after the end of exploration"):
        scan_sh1.load(costed.config, {})


# 7. Imports, not copies, and the cost


FROM_T1 = ("_bars_of", "_held_bars", "recheck_exits", "_agree", "_has_figure")
FROM_SCAN = ("_sum_by_day", "settlement_charges", "funding_gaps", "funding_flags", "_held_days", "_gap_days")


def test_the_helpers_are_called_through_scan_t1_and_scan_and_none_of_them_is_defined_here() -> None:
    text = Path(scan_sh1.__file__).read_text(encoding="utf-8")

    for name in (*FROM_T1, "_groups", *FROM_SCAN, "centered_series"):
        assert not re.search(rf"^\s*(?:def|class)\s+{re.escape(name)}\b", text, flags=re.MULTILINE), name
    for name in FROM_T1:
        assert f"scan_t1.{name}(" in text, name
    for name in (*FROM_SCAN, "centered_series"):
        assert f"scan.{name}(" in text, name
    assert "scan_t1.LineSeries._groups(" in text and "scan_t1.config_of(" in text
    assert "from sandbox.scan_t1 import" not in text and "from sandbox.scan import" not in text
    assert scan_sh1.LineSeries.__bases__ == (object,)
    own = {
        name
        for name, value in vars(scan_sh1).items()
        if callable(value) and getattr(value, "__module__", None) == scan_sh1.__name__ and not name.startswith("__")
    }
    assert {"config_of", "judged_rows", "load", "series_reader", "verify_artifacts"} <= own
    assert sorted(scan_sh1.__all__) == sorted(
        ["LineSeries", "config_of", "judged_rows", "load", "series_reader", "verify_artifacts"]
    )


def test_the_module_names_no_selection_term_and_keeps_to_the_style() -> None:
    text = Path(scan_sh1.__file__).read_text(encoding="utf-8")

    for term in ("dsr", "deflated", "threshold", "nominee", "qualif", "rank"):
        assert term not in text.lower(), term
    assert text.isascii()
    assert max(len(line) for line in text.splitlines()) <= 120
    doc = scan_sh1.__doc__ or ""
    assert "A6.5" in doc and "entry inside a bar" in doc and "Overlapping trades" in doc


def test_the_docstring_of_booked_funding_names_the_day_of_the_settlement_and_not_the_old_ruling() -> None:
    doc = sh1_scoring.booked_funding.__doc__ or ""

    assert "UTC day of its settlement" in doc
    assert "books it the same way" not in doc


def test_the_wall_seconds_of_the_reader_for_one_line_of_the_planted_world(costed: World) -> None:
    reader = scan_sh1.series_reader(costed.root, costed.market, costed.rows)
    bars = sum(len(coin.frame.frame) for coin in costed.coins.values())

    started = time.perf_counter()
    series = reader(L_ALL, "5m")
    seconds = time.perf_counter() - started

    print(f"scan_sh1 reader: one line of {len(COINS3)} coins and {bars} bars took {seconds:.3f} s")
    assert series.has_series
