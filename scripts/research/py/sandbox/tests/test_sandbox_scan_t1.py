"""Tests for sandbox.scan_t1 and the T1 entry of sandbox.scan (build brief 30e), on synthetic data only.

Two worlds. The first is ten coins of seeded hourly bars (with their 4h and 1d aggregates) scored by the study's own
code and written by its own artifact writer: the builder is checked against an independent rebuild from the engine's
per-bar arrays, against `scan.build_series` for the baselines, and against deliberately broken artifacts. The exit
recheck is also run on hand-built bars, one case per kind of exit. The second is a world whose daily bars carry
planted regimes of drift, run once through the runner and the scan end to end. Every bar and funding row of every
fixture lies before 2025-01-01.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import inspect
import json
import re
import runpy
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_t1_bars as bt
import test_sandbox_t1_study as st

from sandbox import EXPLORE_END_MS, runlog, runner, scan, scan_t1, t1_cells, t1_declaration
from sandbox.bars import DAY_MS, INTERVAL_MS, resample
from sandbox.measures import HOUR_MS, baseline_episodes, rule_trades
from sandbox.studies import t1_time_series as m
from sandbox.t1_declaration import Cell

STUDY = "t1_time_series"
LOGGED = "sandbox.studies.t1_time_series"
SCAN_NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
FAST_RESAMPLES = 100
COUNT = 24 * 40  # 40 days of hourly bars from 2024-11-18, so the last bar closes on 2024-12-28
TIMEFRAMES = ("1h", "4h", "1d")

# A cell of each family and exit, at 1h and at 4h (the 1d bars of this world hold 40 days).
BASE_LINES = (
    ("don20", "s2tp4", 0),  # stop and target
    ("zs20-2", "s2sig", 1),  # stop and signal, the delay arm
    ("tsm30", "t10", 0),  # time stop
    ("rsi14-30", "tr2", 0),  # trailing stop
    ("ma10-50", "sig", 0),  # signal exit, flips
    ("don20", "s2t40", 0),  # stop and time
    ("zs20-3", "tr4", 1),  # trailing stop, the delay arm
    ("tsm90", "t40", 0),  # time stop
)
SCORED_TIMEFRAMES = ("1h", "4h")


def _lines(timeframe: str) -> list[Cell]:
    return [Cell(entry, exit_id, timeframe, "f", delay) for entry, exit_id, delay in BASE_LINES]


# 1. World A: ten coins, scored and written by the study


def _funding_frame(first_open: int) -> pd.DataFrame:
    """Settlements every 8 hours from one interval before the first bar to well past the last, one millisecond late."""
    start = first_open // (8 * HOUR_MS) * (8 * HOUR_MS) - 8 * HOUR_MS
    rows = bt.settle_rows(start, 140)
    return pd.DataFrame(
        {
            "time": np.array([t for t, _ in rows], dtype=np.int64),
            "rate": np.array([r for _, r in rows], dtype=np.float64),
            "intervalHours": np.full(len(rows), 8.0),
        }
    )


def _market_of(frames: dict[str, dict[str, pd.DataFrame]], funding: dict[str, pd.DataFrame]) -> scan.Market:
    return scan.Market(
        bars=frames,
        costs={tf: {symbol: m.cost_of(symbol) for symbol in frames[tf]} for tf in frames},
        funding=funding,
        hour_span={
            symbol: (int(f["openTime"].iloc[0]), int(f["openTime"].iloc[-1]) + HOUR_MS)
            for symbol, f in frames["1h"].items()
        },
    )


@dataclasses.dataclass(frozen=True)
class World:
    frames: dict[str, dict[str, pd.DataFrame]]
    funding: dict[str, pd.DataFrame]
    basis: m.Basis
    market: scan.Market
    run_dir: Path
    rows: dict[str, dict[str, Any]]
    record_ids: tuple[str, ...]


def _rows_of(record_ids: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    return {rid: {"figures": [{"label": "perp", "net": 0.0}]} for rid in record_ids}


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> World:
    perp = {s: bt.hourly(30 + i, 10.0 * (i + 1), COUNT) for i, s in enumerate(m.SIGNAL_COINS)}
    frames: dict[str, dict[str, pd.DataFrame]] = {
        "1h": dict(perp),
        "4h": {s: resample(f, "1h", "4h")[0] for s, f in perp.items()},
        "1d": {s: resample(f, "1h", "1d")[0] for s, f in perp.items()},
    }
    funding = {s: _funding_frame(int(f["openTime"].iloc[0])) for s, f in perp.items()}
    basis = m.Basis(frames=frames, funding=funding, costs={s: m.cost_of(s) for s in perp})
    scored: list[m.Scored] = []
    for timeframe in SCORED_TIMEFRAMES:
        scored.extend(m.score_timeframe(basis, timeframe, _lines(timeframe)))
    run_dir = tmp_path_factory.mktemp("scan-t1-artifacts")
    m.write_artifacts(scored, basis, run_dir)
    ids = tuple(line.record_id for line in scored)
    return World(frames, funding, basis, _market_of(frames, funding), run_dir, _rows_of(ids), ids)


def _series(world: World, run_dir: Path | None = None, market: scan.Market | None = None) -> scan_t1.LineSeries:
    return scan_t1.series_reader(run_dir or world.run_dir, market or world.market, world.rows)


def _timeframe_of(record_id: str) -> str:
    return m.traits_of(record_id).timeframe


def _naive_funding(
    open_time: np.ndarray, step: int, funding: pd.DataFrame, sign: int, entry: int, leave: int, ended: bool
) -> list[tuple[int, float]]:
    """(day, charge) of every settlement in (entryTime, exitTime] of one trade, written out one by one."""
    entry_time = int(open_time[entry])
    exit_time = int(open_time[leave]) + (step if ended else 0)
    out = []
    for time, rate in zip(funding["time"].tolist(), funding["rate"].tolist(), strict=True):
        rounded = (int(time) + HOUR_MS // 2) // HOUR_MS * HOUR_MS
        if entry_time < rounded <= exit_time:
            out.append((rounded // DAY_MS * DAY_MS, sign * float(rate)))
    return out


def _expected(world: World, record_id: str) -> dict[str, Any]:
    """The series of a line, rebuilt from the engine's own per-bar arrays (a cell) or from M1's trades (a baseline),
    with the funding charged settlement by settlement. Nothing here is the builder's code."""
    traits = m.traits_of(record_id)
    timeframe = traits.timeframe
    step = INTERVAL_MS[timeframe]
    prep = m.prepare(world.frames[timeframe], timeframe, world.basis.costs, world.funding)
    total: dict[int, float] = {}
    free: dict[int, float] = {}
    held_coin_days = 0
    for symbol in m.SIGNAL_COINS:
        frame = world.frames[timeframe][symbol]
        open_time = frame["openTime"].to_numpy(dtype=np.int64)
        o, c = frame["open"].to_numpy(), frame["close"].to_numpy()
        r = np.empty(len(o))
        r[:-1] = np.log(o[1:] / o[:-1])
        r[-1] = np.log(c[-1] / o[-1])
        drift = float(np.mean(np.expm1(r)))
        cost = world.basis.costs[symbol]
        term = np.zeros(len(o))
        term_free = np.zeros(len(o))
        held = np.zeros(len(o), dtype=bool)
        charges: list[tuple[int, float]] = []
        if traits.control:
            frame_trades, _ = rule_trades(baseline_episodes(frame), frame, step, delay=0, mark_open_at_end=True)
            for t in frame_trades.itertuples():
                sign, entry, leave, ended = int(t.sign), int(t.entryIdx), int(t.exitIdx), bool(t.markedOpen)
                last = leave if ended else leave - 1
                for b in range(entry, last + 1):
                    term[b] += sign * np.expm1(r[b])
                    term_free[b] += sign * (np.expm1(r[b]) - drift)
                    held[b] = True
                term[entry] -= cost
                term[leave] -= cost
                term_free[entry] -= cost
                term_free[leave] -= cost
                charges += _naive_funding(open_time, step, world.funding[symbol], sign, entry, leave, ended)
        else:
            cell = t1_declaration.parse_cell_id(record_id)
            state, fresh_long, fresh_short = prep.signals(symbol, cell.entry)
            a = prep.arrays[symbol]
            run = t1_cells.run_cell(
                a.open,
                a.high,
                a.low,
                a.close,
                a.unit,
                state,
                fresh_long,
                fresh_short,
                t1_cells.exit_rule(cell.exit),
                cell.delay,
                cost,
                flip=t1_cells.flips(cell.entry),
            )
            side = run.side.astype(np.float64)
            term = side * (run.rel - 1.0) - run.cost
            term_free = side * (run.rel - 1.0 - drift) - run.cost
            held = run.held
            for t in run.trades.itertuples():
                charges += _naive_funding(
                    open_time,
                    step,
                    world.funding[symbol],
                    int(t.sign),
                    int(t.entryIdx),
                    int(t.exitIdx),
                    t.exitKind == t1_cells.KIND_END,
                )
        day = open_time // DAY_MS * DAY_MS
        for d, a_, b_ in zip(day.tolist(), term.tolist(), term_free.tolist(), strict=True):
            total[d] = total.get(d, 0.0) + a_ / 10
            free[d] = free.get(d, 0.0) + b_ / 10
        for d, charge in charges:
            total[d] = total.get(d, 0.0) - charge / 10
            free[d] = free.get(d, 0.0) - charge / 10
        held_coin_days += len(np.unique(day[held]))
    days = np.array(sorted(total), dtype=np.int64)
    return {
        "days": days,
        "values": np.array([total[d] for d in days.tolist()]),
        "free": np.array([free[d] for d in days.tolist()]),
        "held": held_coin_days,
    }


def test_the_world_holds_every_kind_of_exit_and_trades_marked_open(world: World) -> None:
    kinds = set()
    for record_id in world.record_ids:
        table = pq.read_table(world.run_dir / m.TRADES_FILE, filters=[("recordId", "=", record_id)])
        kinds |= set(table.column("exitKind").to_pylist())
    assert kinds == set(t1_cells.EXIT_KINDS)


ALL_IDS = tuple(f"t1-{e}-{x}-{tf}-f-d{d}" for e, x, d in BASE_LINES for tf in SCORED_TIMEFRAMES) + tuple(
    f"t1-baseline-{tf}" for tf in SCORED_TIMEFRAMES
)


@pytest.mark.parametrize("record_id", ALL_IDS)
def test_the_builder_reproduces_the_series_of_every_line(world: World, record_id: str) -> None:
    expected = _expected(world, record_id)

    built = _series(world)(record_id, _timeframe_of(record_id))

    assert np.array_equal(built.days, expected["days"])
    assert np.allclose(built.values, expected["values"], rtol=1e-9, atol=1e-15)
    assert np.allclose(built.drift_free, expected["free"], rtol=1e-9, atol=1e-15)
    assert built.held_coin_days == expected["held"] > 0
    assert built.coins == tuple(sorted(m.SIGNAL_COINS)) and built.n_coins == 10 and built.has_series
    assert built.uncovered_coin_days == 0 and built.uncovered_by_kind == {"a": 0, "b": 0, "c": 0}
    assert built.funding_flags == {}


@pytest.mark.parametrize("timeframe", SCORED_TIMEFRAMES)
def test_a_baseline_is_what_the_scan_builds_for_m1_s_baseline_from_the_same_files(world: World, timeframe: str) -> None:
    """The baseline is M1's rule on the same bars. `scan.build_series` rebuilds M1's records with its own code: it must
    give the same series, which ties `m`, the bar close of the gaps, the cost and the funding days to the scan's own."""
    record_id = f"t1-baseline-{timeframe}"
    trades = pq.read_table(world.run_dir / m.TRADES_FILE).to_pandas()
    daily = pq.read_table(world.run_dir / m.DAILY_FILE).to_pandas()
    reference = scan.build_series(
        record_id,
        world.market.bars[timeframe],
        world.market.costs[timeframe],
        world.market.funding,
        trades[trades["recordId"] == record_id],
        daily[daily["recordId"] == record_id],
        INTERVAL_MS[timeframe],
        world.market.hour_span,
    )

    built = _series(world)(record_id, timeframe)

    assert reference.coins == built.coins and np.array_equal(reference.days, built.days)
    assert np.allclose(built.values, reference.values, rtol=1e-12, atol=1e-15)
    assert np.allclose(built.drift_free, reference.drift_free, rtol=1e-12, atol=1e-15)
    assert (built.held_coin_days, built.uncovered_coin_days) == (
        reference.held_coin_days,
        reference.uncovered_coin_days,
    )
    assert dict(built.uncovered_by_kind) == dict(reference.uncovered_by_kind)


@pytest.mark.parametrize(("record_id", "end_pays_exit"), [("t1-tsm30-t10-1h-f-d0", False), ("t1-baseline-1h", True)])
def test_an_end_trade_pays_its_entry_only_in_a_cell_and_both_sides_in_a_baseline(
    world: World, record_id: str, end_pays_exit: bool
) -> None:
    """The cost convention of the study, read off its stored daily rows: the builder reproduces them (see the test
    above), so it charges the same."""
    trades = pq.read_table(world.run_dir / m.TRADES_FILE, filters=[("recordId", "=", record_id)]).to_pandas()
    daily = pq.read_table(world.run_dir / m.DAILY_FILE, filters=[("recordId", "=", record_id)]).to_pandas()
    assert (trades["exitKind"] == t1_cells.KIND_END).any()
    expected = 0.0
    for symbol in m.SIGNAL_COINS:
        mine = trades[trades["symbol"] == symbol]
        exits = len(mine) if end_pays_exit else int((mine["exitKind"] != t1_cells.KIND_END).sum())
        expected += m.cost_of(symbol) * (len(mine) + exits)

    assert float(daily["cost"].sum()) == pytest.approx(expected, rel=1e-9)
    assert _series(world)(record_id, "1h").has_series


def test_a_gap_in_the_funding_data_is_counted_by_kind_on_the_held_coin_days_of_a_line(
    world: World, tmp_path: Path
) -> None:
    """Every coin has no settlement from 2024-12-01 08:00 to 2024-12-04 00:00, in the study's own basis too: the gap
    is counted on the days of held bars that it meets, once per coin and day."""
    lo_ms = int(datetime(2024, 12, 1, 8, tzinfo=UTC).timestamp() * 1000)
    hi_ms = int(datetime(2024, 12, 4, tzinfo=UTC).timestamp() * 1000)
    holed = {s: f[(f["time"] < lo_ms) | (f["time"] >= hi_ms)].reset_index(drop=True) for s, f in world.funding.items()}
    basis = m.Basis(frames=world.frames, funding=holed, costs=world.basis.costs)
    cell = Cell("ma10-50", "sig", "1h", "f", 0)
    scored = m.score_timeframe(basis, "1h", [cell])
    m.write_artifacts(scored, basis, tmp_path)
    market = _market_of(world.frames, holed)
    expected = 0
    prep = m.prepare(world.frames["1h"], "1h", world.basis.costs, None)
    for symbol in m.SIGNAL_COINS:
        a = prep.arrays[symbol]
        state, fresh_long, fresh_short = prep.signals(symbol, cell.entry)
        run = t1_cells.run_cell(
            a.open,
            a.high,
            a.low,
            a.close,
            a.unit,
            state,
            fresh_long,
            fresh_short,
            t1_cells.exit_rule(cell.exit),
            cell.delay,
            world.basis.costs[symbol],
            flip=t1_cells.flips(cell.entry),
        )
        gaps = scan.funding_gaps(holed[symbol], int(a.open_time[0]), int(a.open_time[-1]) + HOUR_MS)
        assert any(g.kind == "a" for g in gaps)
        close = a.open_time + HOUR_MS
        meets = np.zeros(len(a.open_time), dtype=bool)
        for g in gaps:
            meets |= (np.maximum(a.open_time + 1, g.first) <= np.minimum(close, g.last)) & run.held
        expected += len(np.unique(a.open_time[meets] // DAY_MS * DAY_MS))

    rid = t1_declaration.cell_id(cell)
    built = scan_t1.series_reader(tmp_path, market, _rows_of(tuple(line.record_id for line in scored)))(rid, "1h")

    assert expected > 0
    assert built.uncovered_coin_days == expected and built.uncovered_by_kind["a"] == expected
    assert built.uncovered_share == expected / built.held_coin_days


def test_funding_that_is_not_the_pull_s_makes_the_reconstruction_refuse(world: World) -> None:
    cut = {s: f.iloc[: len(f) // 2].reset_index(drop=True) for s, f in world.funding.items()}

    with pytest.raises(scan.ScanError, match="funding: "):
        _series(world, market=_market_of(world.frames, cut))("t1-ma10-50-sig-1h-f-d0", "1h")


def test_a_line_that_is_not_a_cell_or_a_baseline_has_no_series_and_a_timeframe_must_be_the_lines(world: World) -> None:
    with pytest.raises(scan.ScanError, match="the scan reads no series of x1-baseline-flat"):
        _series(world)("x1-baseline-flat", "1h")
    with pytest.raises(scan.ScanError, match="has no series on the timeframe 4h"):
        _series(world)("t1-tsm30-t10-1h-f-d0", "4h")


# 2. The exit recheck, on hand-built bars, one case per kind of exit

N_HAND = 12
LONG, SHORT = 1, -1


def _hand_bars(o: list[float] | None = None, **edits: dict[int, float]) -> scan_t1._Bars:
    """Twelve bars at 100 with a range of 99.5 to 100.5 and a unit of 1, with the given prices changed. `edits` maps
    `open`, `high`, `low` or `close` to {bar: price}."""
    arrays = {
        "open": np.full(N_HAND, 100.0),
        "high": np.full(N_HAND, 100.5),
        "low": np.full(N_HAND, 99.5),
        "close": np.full(N_HAND, 100.0),
    }
    for name, changes in edits.items():
        for bar, price in changes.items():
            arrays[name][bar] = price
    open_time = 1_732_000_000_000 + np.arange(N_HAND, dtype=np.int64) * HOUR_MS
    return scan_t1._Bars(
        open_time=open_time,
        open=arrays["open"],
        high=arrays["high"],
        low=arrays["low"],
        close=arrays["close"],
        unit=np.ones(N_HAND),
        drift=0.0,
        bar_close=open_time + HOUR_MS,
        day=open_time // DAY_MS * DAY_MS,
    )


def _hand_trade(
    kind: str,
    exit_idx: int,
    exit_price: float,
    *,
    sign: int = LONG,
    entry: int = 2,
    delay: int = 0,
    stop: float = np.nan,
    target: float = np.nan,
    entry_price: float = 100.0,
    unit: float = 1.0,
) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "sign": [sign],
            "signalIdx": [entry - 1 - delay],
            "entryIdx": [entry],
            "exitIdx": [exit_idx],
            "entryPrice": [entry_price],
            "exitPrice": [exit_price],
            "unit": [unit],
            "exitKind": [kind],
            "intrabar": [kind in ("stop", "trail", "target")],
            "stopLevel": [stop],
            "targetLevel": [target],
            "exitSignalIdx": [exit_idx - 1 - delay if kind == "signal" else -1],
            "markedOpen": [kind == "end"],
        }
    )


def _recheck(bars: scan_t1._Bars, trades: pd.DataFrame, exit_id: str | t1_cells.ExitRule, delay: int = 0) -> None:
    rule = t1_cells.exit_rule(exit_id) if isinstance(exit_id, str) else exit_id
    scan_t1.recheck_exits("t1-hand X", bars, trades, rule, delay)


def _refused(
    bars: scan_t1._Bars, trades: pd.DataFrame, exit_id: str | t1_cells.ExitRule, match: str, delay: int = 0
) -> None:
    with pytest.raises(scan.ScanError, match=match) as caught:
        _recheck(bars, trades, exit_id, delay)
    message = str(caught.value)
    assert message.startswith("reconstruction: t1-hand X: ") and "\n" not in message
    assert not re.search(r"\d", message.replace("t1-hand X", ""))  # no value, no index, no bar number


ExitRule_STOP2_TIME3 = t1_cells.ExitRule(2.0, None, None, 3, False)
S2TP4 = {"stop": 98.0, "target": 104.0}


def test_a_stop_exit_fills_at_its_level_a_touch_at_equality_counts_and_a_stop_above_it_does_not() -> None:
    bars = _hand_bars(low={5: 97.5})
    _recheck(bars, _hand_trade("stop", 5, 98.0, **S2TP4), "s2tp4")
    _recheck(_hand_bars(low={5: 98.0}), _hand_trade("stop", 5, 98.0, **S2TP4), "s2tp4")  # touched at equality
    _refused(
        _hand_bars(low={5: 98.01}),
        _hand_trade("stop", 5, 98.0, **S2TP4),
        "s2tp4",
        "exit bar of a stop exit does not touch",
    )
    _refused(bars, _hand_trade("stop", 5, 98.5, **S2TP4), "s2tp4", "exitPrice of a stop exit is not the fill")


def test_a_gap_open_through_the_stop_fills_at_the_open_not_at_the_level() -> None:
    bars = _hand_bars(open={5: 96.0}, high={5: 96.5}, low={5: 95.5})

    _recheck(bars, _hand_trade("stop", 5, 96.0, **S2TP4), "s2tp4")
    _refused(bars, _hand_trade("stop", 5, 98.0, **S2TP4), "s2tp4", "exitPrice of a stop exit is not the fill")


def test_a_bar_that_touches_the_stop_and_trades_beyond_the_target_exits_at_the_stop() -> None:
    bars = _hand_bars(high={5: 105.0}, low={5: 97.0})

    _recheck(bars, _hand_trade("stop", 5, 98.0, **S2TP4), "s2tp4")
    _refused(
        bars, _hand_trade("target", 5, 104.0, **S2TP4), "s2tp4", "does not trade beyond the target, or touches the stop"
    )


def test_a_target_fills_at_its_level_only_when_the_bar_trades_beyond_it() -> None:
    _recheck(_hand_bars(high={5: 104.5}), _hand_trade("target", 5, 104.0, **S2TP4), "s2tp4")
    # A bar whose high only reaches the target: the limit order is not filled, the trade is not exited here.
    _refused(
        _hand_bars(high={5: 104.0}),
        _hand_trade("target", 5, 104.0, **S2TP4),
        "s2tp4",
        "does not trade beyond the target",
    )
    _refused(
        _hand_bars(high={5: 104.5}),
        _hand_trade("target", 5, 104.5, **S2TP4),
        "s2tp4",
        "exitPrice of a target exit is not the target level",
    )


def test_a_gap_open_beyond_the_target_still_fills_at_the_target() -> None:
    bars = _hand_bars(open={5: 106.0}, high={5: 107.0}, low={5: 105.5})

    _recheck(bars, _hand_trade("target", 5, 104.0, **S2TP4), "s2tp4")


def test_a_short_is_the_mirror_of_a_long() -> None:
    levels = {"stop": 102.0, "target": 96.0}
    _recheck(_hand_bars(high={5: 102.5}), _hand_trade("stop", 5, 102.0, sign=SHORT, **levels), "s2tp4")
    _recheck(
        _hand_bars(open={5: 103.0}, high={5: 103.5}, low={5: 102.5}),
        _hand_trade("stop", 5, 103.0, sign=SHORT, **levels),
        "s2tp4",
    )
    _recheck(_hand_bars(low={5: 95.5}), _hand_trade("target", 5, 96.0, sign=SHORT, **levels), "s2tp4")
    _refused(
        _hand_bars(low={5: 96.0}),
        _hand_trade("target", 5, 96.0, sign=SHORT, **levels),
        "s2tp4",
        "does not trade beyond the target",
    )


def test_a_level_that_is_touched_before_the_exit_bar_is_refused() -> None:
    bars = _hand_bars(low={4: 97.5, 7: 97.5})

    _refused(bars, _hand_trade("stop", 7, 98.0, **S2TP4), "s2tp4", "a level is touched before the exit bar")
    # A target that was traded beyond earlier, and a gap open earlier, are the same.
    _refused(
        _hand_bars(high={4: 104.5}, low={7: 97.5}),
        _hand_trade("stop", 7, 98.0, **S2TP4),
        "s2tp4",
        "a level is touched before the exit bar",
    )
    _refused(
        _hand_bars(open={4: 97.0}, high={4: 97.5}, low={4: 96.5}),
        _hand_trade("time", 5, 100.0, stop=98.0),
        ExitRule_STOP2_TIME3,
        "a level is touched before the exit bar",
    )


def test_a_stop_level_that_is_not_the_entry_less_the_distance_is_refused_whatever_the_bars_say() -> None:
    bars = _hand_bars(low={5: 97.5})

    _refused(
        bars, _hand_trade("stop", 5, 97.9, stop=97.9, target=104.0), "s2tp4", "a stopLevel is not the entry price less"
    )
    _refused(
        bars,
        _hand_trade("stop", 5, 98.0, stop=98.0, target=104.1),
        "s2tp4",
        "a targetLevel is not the entry price plus",
    )
    _refused(
        bars,
        _hand_trade("stop", 5, 98.0, stop=98.0, target=104.0, unit=1.5),
        "s2tp4",
        "a unit is not the ATR of its signal bar",
    )
    _refused(
        bars,
        _hand_trade("stop", 5, 98.0, stop=98.0, target=104.0, entry_price=100.5),
        "s2tp4",
        "an entryPrice is not the open",
    )


def test_a_trailing_stop_follows_the_highest_high_through_the_previous_bar() -> None:
    # Entry at bar 2 with P0 = 100 and a unit of 1: the level of bar 2 is 100 - 2 = 98, of bar 3 it is 101 - 2 = 99
    # (bar 2 reached 101), of bar 4 it is 103 - 2 = 101 (bar 3 reached 103). Bar 4 opens above it and trades down to it.
    edits = {"high": {2: 101.0, 3: 103.0, 4: 102.5}, "open": {4: 102.0}, "low": {4: 100.5}}
    bars = _hand_bars(**edits)

    _recheck(bars, _hand_trade("trail", 4, 101.0, stop=101.0), "tr2")
    _refused(bars, _hand_trade("trail", 4, 101.0, stop=99.0), "tr2", "a stopLevel is not the trailing level")
    _refused(
        bars, _hand_trade("trail", 4, 99.0, stop=101.0), "tr2", "exitPrice of a trailing stop exit is not the fill"
    )
    # The bar's own high does not lift the level that its own low is tested against: a low of 101.5 stays above 101.
    above = _hand_bars(**{**edits, "low": {4: 101.5}})
    _refused(
        above, _hand_trade("trail", 4, 101.0, stop=101.0), "tr2", "exit bar of a trailing stop exit does not touch"
    )
    # A low through the level of an earlier bar ends the trade there, so a later exit bar is refused.
    early = _hand_bars(**{**edits, "low": {4: 100.5, 3: 98.9}})
    _refused(early, _hand_trade("trail", 4, 101.0, stop=101.0), "tr2", "a level is touched before the exit bar")
    # A gap open through the level fills at the open.
    gapped = _hand_bars(**{**edits, "open": {4: 100.0}})
    _recheck(gapped, _hand_trade("trail", 4, 100.0, stop=101.0), "tr2")
    # A short trails the lowest low: levels 102, 101 and 99, bar 4 opens below 99 and trades up to it.
    short = _hand_bars(low={2: 99.0, 3: 97.0, 4: 97.5}, open={4: 98.0}, high={4: 99.5})
    _recheck(short, _hand_trade("trail", 4, 99.0, sign=SHORT, stop=99.0), "tr2")


def test_a_time_stop_exits_at_the_open_of_entry_plus_the_bars() -> None:
    rule = t1_cells.ExitRule(None, None, None, 3, False)
    bars = _hand_bars(open={5: 101.0})

    _recheck(bars, _hand_trade("time", 5, 101.0), rule)
    _refused(bars, _hand_trade("time", 6, 100.0), rule, "a time stop does not exit at")
    _refused(bars, _hand_trade("time", 5, 100.5), rule, "an exitPrice of an open-based exit is not the open")


def test_a_signal_exit_fills_at_the_open_of_its_bar_and_names_its_signal_bar() -> None:
    bars = _hand_bars(open={5: 101.0})

    _recheck(bars, _hand_trade("signal", 5, 101.0), "sig")
    _recheck(bars, _hand_trade("signal", 6, 100.0, entry=3, delay=1), "sig", delay=1)
    wrong = _hand_trade("signal", 5, 101.0)
    wrong["exitSignalIdx"] = 3
    _refused(bars, wrong, "sig", "exitSignalIdx does not name")
    _refused(bars, _hand_trade("time", 5, 101.0), "sig", "an exitKind is not one the exit rule of the cell has")


def test_a_trade_marked_open_ends_on_the_last_bar_at_its_close() -> None:
    bars = _hand_bars(close={N_HAND - 1: 100.7})
    rule = t1_cells.ExitRule(None, None, None, 10, False)

    _recheck(bars, _hand_trade("end", N_HAND - 1, 100.7, entry=9), rule)
    _refused(bars, _hand_trade("end", N_HAND - 1, 100.0, entry=9), rule, "does not end on the last bar at its close")
    _refused(bars, _hand_trade("end", N_HAND - 2, 100.7, entry=9), rule, "does not end on the last bar at its close")
    # A time stop of two bars from bar 9 falls on bar 11, inside the data: the trade cannot still be open.
    _refused(
        bars,
        _hand_trade("end", N_HAND - 1, 100.7, entry=9),
        t1_cells.ExitRule(None, None, None, 2, False),
        "although its time stop falls inside",
    )


def test_a_trade_marked_open_that_is_not_the_last_and_two_trades_that_overlap_are_refused() -> None:
    bars = _hand_bars()
    rule = t1_cells.ExitRule(None, None, None, 10, False)
    first = _hand_trade("end", N_HAND - 1, 100.0, entry=3)
    second = _hand_trade("end", N_HAND - 1, 100.0, entry=5)
    _refused(bars, pd.concat([first, second], ignore_index=True), rule, "a trade marked open is not the last trade")
    one = _hand_trade("signal", 6, 100.0)
    two = _hand_trade("signal", 8, 100.0, entry=4)
    _refused(bars, pd.concat([one, two], ignore_index=True), "sig", "hold the same bar")
    _refused(bars, pd.concat([two, one], ignore_index=True), "sig", "not in the order of their entry bars")


def test_a_baseline_trade_has_no_level_and_no_unit_and_exits_on_a_signal_or_the_end() -> None:
    bars = _hand_bars()
    base = _hand_trade("signal", 5, 100.0, unit=np.nan)

    scan_t1.recheck_exits("t1-hand X", bars, base, None, 0)
    with pytest.raises(scan.ScanError, match="carries a unit or a level"):
        scan_t1.recheck_exits("t1-hand X", bars, _hand_trade("signal", 5, 100.0), None, 0)
    with pytest.raises(scan.ScanError, match="an exit other than a signal exit"):
        scan_t1.recheck_exits("t1-hand X", bars, _hand_trade("time", 5, 100.0, unit=np.nan), None, 0)


def test_a_rule_without_a_level_stores_none() -> None:
    bars = _hand_bars()

    _refused(
        bars,
        _hand_trade("signal", 5, 100.0, stop=98.0),
        "sig",
        "a stopLevel is stored for an exit rule that has no stop",
    )
    _refused(
        bars,
        _hand_trade("signal", 5, 100.0, target=104.0),
        "sig",
        "a targetLevel is stored for an exit rule that has no target",
    )


def test_a_side_an_interval_and_an_intrabar_flag_that_do_not_fit_are_refused() -> None:
    bars = _hand_bars(low={5: 97.5})
    flag = _hand_trade("stop", 5, 98.0, **S2TP4)
    flag["intrabar"] = False
    _refused(bars, flag, "s2tp4", "intrabar is not the trades that a stop")
    marked = _hand_trade("stop", 5, 98.0, **S2TP4)
    marked["markedOpen"] = True
    _refused(bars, marked, "s2tp4", "markedOpen is not the trades of kind end")
    side = _hand_trade("stop", 5, 98.0, sign=0, **S2TP4)
    _refused(bars, side, "s2tp4", "a side that is neither long nor short")
    moved = _hand_trade("stop", 5, 98.0, **S2TP4)
    moved["signalIdx"] = 0
    _refused(bars, moved, "s2tp4", "entryIdx is not the signal bar plus one")
    _refused(
        bars, _hand_trade("unknown", 5, 98.0, **S2TP4), "s2tp4", "an exitKind is not one of the kinds of the engine"
    )


# 3. The registry entry

# `item_2` and `_judge_cell` were re-pinned for the code of Amendment 5 (A5.6, approved by the owner 2026-12-13).
# `_judge_cell` was re-pinned again for the code of Amendment 6 (A6.6 items 3 and 6, approved by the owner 2026-12-15).
FROZEN = {
    "item_1": "bccbe68bcceae462f3b967d2bc03a3177a3c132935b0607fd454eb749a353a6e",
    "item_2": "0d522d7cc8c14183bc31e472d2180e2f6827af7f5414bd830836042181967a03",
    "item_3": "da034adde3cf16ff20ef4c5213f2f243cab9716e0e0f96eeecf7d6a99e261c82",
    "item_4": "3c819c521fe51518badaca084f8dd2b73e80bca16a30b527d3c28942c6a75636",
    "item_5": "92f276bc0a23f1d39fb7425d48fbd4840e7e6c2b7fea41bd8731de7a014328d8",
    "item_6": "9835994dd8766da5225754d6654fed29e38d054f0c9917e18d627e307f747aff",
    "item_7": "9d0c4a5d1c4bebb5990fa2d115e012510a3ca91f90a3eaf91c14e41213ce3485",
    "_judge_cell": "d88b771903bcbc61d0023da5b0bc44c6197c4f1211a7c1961d3c2b48ec082041",
    "combine": "834ff91e14895dd73a0189e542238e047844d24f2ff054c5dfaf376f4c0da483",
    "ordered_qualifying": "19c919991ee61f30d6f2a6b0d2ef444063cd83151fb3691dd38cd745a07f60be",
    "complete_runs": "6ef098bd8eb10e4846fcfcb2b464250c59f95d9aee1e3364910b843806b1b3bf",
    "verify_artifacts": "19e1ad649749503c498d528661bfb2b4796e2794600513e0cf4b7df9a7c09232",
    "build_series": "bbca8d7e1edc07cfe6ba7bbe5eeb2086e518495e747a4616e1bc756ee145280d",
    "_coin_days": "04b262c12db0b3940eecb18ff29751664d82b94bcf105dc9cb377db5a7a59aee",
}


def test_the_registry_entry_validates_and_names_the_study() -> None:
    spec = scan.STUDIES[STUDY]

    scan.check_registry_counts(scan.STUDIES)
    assert spec.name == STUDY and spec.logged_name == m.__name__ == LOGGED
    assert spec.planned_cells == 675 == t1_declaration.N_TRIAL_LINES + 3
    assert (spec.fitted, spec.fitted_keys, spec.eras) == (False, (), ("perp",))
    assert spec.timeframes == ("1h", "4h", "1d")
    assert (spec.book, spec.extra_charged_ids, spec.reader) == (False, (), scan_t1.__name__)
    assert spec.config_of is scan._t1_config and spec.load is scan._t1_load
    assert len(spec.cells) == 336
    trial_ids = {t1_declaration.cell_id(c) for c in t1_declaration.trial_lines()}
    assert {cell.record_id for cell in spec.cells} | {cell.arm_id for cell in spec.cells} == trial_ids
    assert {cell.baseline_id for cell in spec.cells} == set(t1_declaration.control_ids())
    assert all(cell.record_id.endswith("-d0") and cell.arm_id == cell.record_id[:-1] + "1" for cell in spec.cells)
    assert spec.charged_ids == trial_ids | set(t1_declaration.control_ids()) and len(spec.charged_ids) == 675


def test_a_cell_names_its_arm_its_baseline_and_a_family_that_is_its_rules() -> None:
    by_id = {cell.record_id: cell for cell in scan.STUDIES[STUDY].cells}

    cell = by_id["t1-ma10-50-sig-1h-f-d0"]

    assert cell.arm_id == "t1-ma10-50-sig-1h-f-d1" and cell.baseline_id == "t1-baseline-1h"
    assert (cell.family, cell.parameter, cell.timeframe) == ("ma10-50-sig", 10, "1h")
    assert by_id["t1-tsm30-t10-4h-f-d0"].baseline_id == "t1-baseline-4h"


def test_the_planned_count_is_23421_and_t1_is_counted_once(tmp_path: Path) -> None:
    registry, briefs = scan.planned_parts()

    assert registry == {
        "m1_atlas": 52,
        "x1_cross_section": 3_370,
        STUDY: 675,
        "c1m_carry_positioning": 1_272,
        "xs2_flow_activity": 329,
        "k1_combinations": 53,
        "ab1_absorption_retest": 195,
        "sh1_short_holds": 287,
        "as1_activity_states": 425,
    }
    assert briefs == {
        "k1_combinations_unrun": 8,
        "dr1_depth_rank": 4,
        "t1_time_series_drafts": 867,
        "c1m_carry_positioning_drafts": 144,
        "xs2_flow_activity_drafts": 416,
        "k1_combinations_drafts": 32,
        "m2_formation": 78,
        "m3_reaction": 380,
        "m4_models": 260,
        "dr2_depth_fade_banded": 4,
        "pz1_positioning_fade_banded": 6,
        "pm1_positioning_module": 13,
        "pm1_positioning_module_unrun": 12,
        "tf1_taker_flow_checks": 7,
        "tf1_charged_sharpe_extra": 1,
        "tf2_taker_flow_spot": 3,
        "edge_audit_scores": 14_528,
    }
    assert sum(registry.values()) + sum(briefs.values()) == 23_421
    assert scan.trials_of(tmp_path) == (23_421, 23_421, 0)
    assert scan.PLANNED_BRIEFS == briefs
    with pytest.raises(scan.ScanError, match="both PLANNED_BRIEFS and STUDIES"):
        scan.check_briefs_not_registered({STUDY: 675}, scan.STUDIES)
    scan.check_briefs_not_registered({}, scan.STUDIES)


def test_the_logged_name_is_the_name_the_runner_logs() -> None:
    assert scan.STUDIES[STUDY].logged_name == "sandbox.studies." + m.__name__.rsplit(".", 1)[1]


def test_the_m1_and_x1_entries_are_what_they_were_at_the_head_before_this_edit() -> None:
    spec = scan.STUDIES["m1_atlas"]
    cells = [[c.record_id, c.family, c.parameter, c.timeframe, c.arm_id, c.baseline_id] for c in spec.cells]
    assert len(cells) == 24 and spec.planned_cells == 52
    assert hashlib.sha256(json.dumps(cells).encode()).hexdigest() == (
        "ad86d0a00f427b4b0c0f7c6e83bfc4a2f67b180192f0ab0e403b807ad41e175c"
    )
    assert (spec.book, spec.extra_charged_ids, spec.reader) == (False, (), None)
    assert spec.config_of is scan._report_config and spec.load is scan._m1_load

    x1 = scan.STUDIES["x1_cross_section"]
    cells = [[c.record_id, c.family, c.parameter, c.timeframe, c.arm_id, c.baseline_id] for c in x1.cells]
    assert len(cells) == 1_680 and x1.planned_cells == 3_370 and x1.timeframes == ("1d",) and x1.book is True
    assert hashlib.sha256(json.dumps(cells).encode()).hexdigest() == (
        "81fb72766846b484e7a8c48a58d6f094edb96b259ffec79675a149909c61ab1d"
    )
    assert x1.reader == "sandbox.scan_x1"


@pytest.mark.parametrize("name", sorted(FROZEN))
def test_the_selection_and_judging_code_of_the_scan_is_the_text_it_was_at_the_head(name: str) -> None:
    """The text of every function that judges, combines, reads the log or builds M1's series is pinned: an edit that
    touches selection logic changes a digest here and needs the owner."""
    assert hashlib.sha256(inspect.getsource(getattr(scan, name)).encode()).hexdigest() == FROZEN[name]


def test_the_thresholds_of_the_scan_are_the_ones_of_the_signed_rule() -> None:
    assert (scan.SEED, scan.RESAMPLES, scan.MEAN_BLOCK_DAYS) == (20261202, 10_000, 20)
    assert (scan.UNCOVERED_MAX_PERCENT, scan.NULL_P_MAX, scan.DEFLATED_MIN) == (1, 0.01, 0.95)
    assert (scan.SIGN_P_MAX, scan.BASELINE_P_MAX, scan.MIN_YEAR_DAYS, scan.MIN_YEARS) == (0.05, 0.05, 180, 3)
    assert (scan.SEALED_BARS_FLOOR, scan.SEALED_LEVEL_Z, scan.ITEMS) == (250, 2.3263, (1, 2, 3, 4, 5, 6, 7))


# 4. Judged rows, the config and the artifact check


def test_judged_rows_relabel_the_figure_keep_a_cell_with_none_and_drop_an_arm_or_control_with_none() -> None:
    figure = {"label": "perp", "net": 0.1, "p": 0.5, "extra": {"pSign": 0.2}}
    empty = {"label": "perp", "net": None, "p": None, "extra": {}}
    up, down = "t1-tsm30-t10-1h-f-d0", "t1-tsm90-t40-4h-f-d0"
    rows = {
        up: {"kind": "trial", "figures": [figure]},
        down: {"kind": "trial", "figures": [empty]},
        "t1-tsm30-t10-1h-f-d1": {"kind": "trial", "figures": [figure]},
        "t1-tsm90-t40-4h-f-d1": {"kind": "trial", "figures": [empty]},
        "t1-baseline-1h": {"kind": "control", "figures": [{"label": "perp", "net": 0.0}]},
        "t1-baseline-4h": {"kind": "control", "figures": [empty]},
    }

    judged = scan_t1.judged_rows(rows)

    assert judged[up]["figures"] == [figure] and judged[up]["kind"] == "trial"
    assert judged[down]["figures"] == []  # a cell with no figure stays: the scan calls it ineligible
    assert "t1-tsm30-t10-1h-f-d1" in judged and "t1-tsm90-t40-4h-f-d1" not in judged
    assert "t1-baseline-1h" in judged and "t1-baseline-4h" not in judged
    assert rows[up]["figures"][0] is figure  # the run's rows are not changed


def test_a_figure_of_another_label_is_not_a_figure_and_pSign_stays_in_the_extra() -> None:
    other = {"label": "other", "net": 0.1}
    mine = {"label": "perp", "net": 0.2, "extra": {"pSign": 0.3}}

    judged = scan_t1.judged_rows({"t1-tsm30-t10-1h-f-d0": {"figures": [other, mine]}})

    assert judged["t1-tsm30-t10-1h-f-d0"]["figures"] == [mine]
    assert judged["t1-tsm30-t10-1h-f-d0"]["figures"][0]["extra"]["pSign"] == 0.3


def test_the_config_comes_from_config_json_in_the_run_folder_unless_the_report_prints_one(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    with pytest.raises(scan.ScanError, match="prints no config and .*config.json does not exist"):
        scan_t1.config_of(run_dir)
    (run_dir / scan_t1.CONFIG_FILE).write_text("{", encoding="utf-8")
    with pytest.raises(scan.ScanError, match="is unreadable"):
        scan_t1.config_of(run_dir)
    (run_dir / scan_t1.CONFIG_FILE).write_text("[1]", encoding="utf-8")
    with pytest.raises(scan.ScanError, match="is not a JSON object"):
        scan_t1.config_of(run_dir)
    (run_dir / scan_t1.CONFIG_FILE).write_text('{"a": 2}', encoding="utf-8")
    assert scan_t1.config_of(run_dir) == {"a": 2}
    (run_dir / "report.md").write_text('# Run\n\n## Config\n\n```json\n{"a": 1}\n```\n', encoding="utf-8")
    assert scan_t1.config_of(run_dir) == {"a": 1}
    assert scan.STUDIES[STUDY].config_of(run_dir) == {"a": 1}


def test_load_reloads_the_treated_bars_the_funding_and_the_span_of_the_ten_coins(tmp_path: Path) -> None:
    perp = {s: bt.hourly(30 + i, 10.0 * (i + 1), bt.COUNT) for i, s in enumerate(m.SIGNAL_COINS)}
    paths = bt.make_world(tmp_path, perp)
    config = st.config_of(paths)

    market = scan_t1.load(config, {})

    assert set(market.bars) == set(TIMEFRAMES) and set(market.funding) == set(m.SIGNAL_COINS)
    for symbol in m.SIGNAL_COINS:
        frame = market.bars["1h"][symbol]
        assert int(frame["openTime"].iloc[-1]) + HOUR_MS <= EXPLORE_END_MS
        assert market.hour_span[symbol] == (int(frame["openTime"].iloc[0]), int(frame["openTime"].iloc[-1]) + HOUR_MS)
        assert market.costs["4h"][symbol] == m.cost_of(symbol)
        assert int(market.funding[symbol]["time"].max()) < EXPLORE_END_MS
    # The study's own loader cut the bars of the fixture that close after 2025-01-01: the last hour is 23:00 UTC.
    assert max(int(f["openTime"].iloc[-1]) for f in market.bars["1h"].values()) + HOUR_MS == EXPLORE_END_MS
    # The reloaded market is the one the builder reads: an entry for every coin at every timeframe.
    assert all(set(market.bars[tf]) == set(m.SIGNAL_COINS) for tf in TIMEFRAMES)
    # The scan's registry entry loads the same market through the reader.
    again = scan.STUDIES[STUDY].load(config, {})
    assert again.hour_span == market.hour_span


def test_load_refuses_a_config_the_study_refuses_and_bars_or_funding_at_the_end_of_exploration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    perp = {s: bt.hourly(30 + i, 10.0 * (i + 1), bt.COUNT) for i, s in enumerate(m.SIGNAL_COINS)}
    paths = bt.make_world(tmp_path, perp)
    config = st.config_of(paths)
    with pytest.raises(scan.ScanError, match="the config of the T1 run is refused by the study"):
        scan_t1.load({**config, "seed": "x"}, {})

    real = m.load_market(paths)

    def late_bars(_: Any) -> Any:
        coin = real["BTCUSDT"]
        frame = coin.bars["1h"].frame
        extra = frame.iloc[[-1]].copy()
        extra["openTime"] = EXPLORE_END_MS
        late = dataclasses.replace(coin.bars["1h"], frame=pd.concat([frame, extra], ignore_index=True))
        return {**real, "BTCUSDT": dataclasses.replace(coin, bars={**coin.bars, "1h": late})}

    monkeypatch.setattr(m, "load_market", late_bars)
    with pytest.raises(scan.ScanError, match="close after the end of exploration"):
        scan_t1.load(config, {})

    def late_funding(_: Any) -> Any:
        coin = real["BTCUSDT"]
        rows = pd.concat(
            [coin.funding, pd.DataFrame({"time": [EXPLORE_END_MS], "rate": [0.0001], "intervalHours": [8.0]})],
            ignore_index=True,
        )
        return {**real, "BTCUSDT": dataclasses.replace(coin, funding=rows)}

    monkeypatch.setattr(m, "load_market", late_funding)
    with pytest.raises(scan.ScanError, match="funding of BTCUSDT holds a row at or after the end of exploration"):
        scan_t1.load(config, {})
    monkeypatch.setattr(m, "load_market", lambda _: (_ for _ in ()).throw(ValueError("torn")))
    with pytest.raises(scan.ScanError, match="the T1 market cannot be reloaded: ValueError: torn"):
        scan_t1.load(config, {})


# 5. Tampering with the artifacts


def _rewrite(path: Path, edit: Any) -> None:
    """Rewrite a parquet file group by group (one group per line, as the study writes it)."""
    source = pq.ParquetFile(path)
    tables = [source.read_row_group(g) for g in range(source.metadata.num_row_groups)]
    schema = source.schema_arrow
    path.unlink()
    with pq.ParquetWriter(path, schema, compression=m.PARQUET_COMPRESSION) as writer:
        for g, table in enumerate(tables):
            writer.write_table(edit(g, table))


def _group_of(path: Path, record_id: str) -> int:
    meta = pq.ParquetFile(path).metadata
    column = pq.ParquetFile(path).schema_arrow.get_field_index("recordId")
    return [str(meta.row_group(g).column(column).statistics.min) for g in range(meta.num_row_groups)].index(record_id)


def _set_column(table: pa.Table, name: str, values: np.ndarray) -> pa.Table:
    index = table.schema.get_field_index(name)
    return table.set_column(index, name, pa.array(values, table.schema.field(name).type))


def _copy_artifacts(world: World, tmp_path: Path) -> Path:
    target = tmp_path / "artifacts"
    shutil.copytree(world.run_dir, target)
    return target


def _trade_of(world: World, kind: str, *, spare_bars: int = 0) -> tuple[str, str, int]:
    """(record id, symbol, row in the group) of a cell trade of the kind, with `spare_bars` free bars after its exit."""
    for record_id in world.record_ids:
        if m.traits_of(record_id).control:
            continue
        table = pq.read_table(world.run_dir / m.TRADES_FILE, filters=[("recordId", "=", record_id)]).to_pandas()
        for row in table.itertuples():
            if row.exitKind != kind:
                continue
            same = table[table["symbol"] == row.symbol]
            later = same[same["entryIdx"] > row.entryIdx]
            gap = int(later["entryIdx"].min()) - int(row.exitIdx) if len(later) else 10**6
            if gap > spare_bars + 1:
                return record_id, str(row.symbol), int(table.index.get_loc(row.Index))
    raise AssertionError(f"the world holds no trade of kind {kind}")


def _tampered(
    world: World, tmp_path: Path, record_id: str, symbol: str, row: int, column: str, shift: Any
) -> scan_t1.LineSeries:
    run_dir = _copy_artifacts(world, tmp_path)
    path = run_dir / m.TRADES_FILE
    group = _group_of(path, record_id)

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        values = table.column(column).to_numpy(zero_copy_only=False).copy()
        values[row] = shift(values[row])
        return _set_column(table, column, values)

    _rewrite(path, edit)
    return _series(world, run_dir)


def _no_figure(message: str, where: str) -> None:
    assert message.startswith("reconstruction: ") and "\n" not in message
    assert not re.search(r"\d", message.replace(where, ""))


@pytest.mark.parametrize(
    ("kind", "column", "shift", "match"),
    [
        ("stop", "exitPrice", lambda v: v * 1.001, "exitPrice of a stop exit is not the fill"),
        ("stop", "stopLevel", lambda v: v * 1.001, "stopLevel is not the entry price less the stop distance"),
        ("target", "targetLevel", lambda v: v * 0.999, "targetLevel is not the entry price plus the target distance"),
        ("target", "exitPrice", lambda v: v * 1.001, "exitPrice of a target exit is not the target level"),
        ("trail", "stopLevel", lambda v: v * 1.001, "stopLevel is not the trailing level"),
        ("time", "exitPrice", lambda v: v * 1.001, "exitPrice of an open-based exit is not the open"),
        ("signal", "exitPrice", lambda v: v * 1.001, "exitPrice of an open-based exit is not the open"),
        ("stop", "unit", lambda v: v * 1.001, "unit is not the ATR of its signal bar"),
        ("stop", "entryPrice", lambda v: v * 1.001, "entryPrice is not the open of its entry bar"),
        ("end", "exitPrice", lambda v: v * 1.001, "does not end on the last bar at its close"),
    ],
)
def test_a_changed_exit_price_level_unit_or_entry_makes_the_builder_raise_and_shows_no_value(
    world: World, tmp_path: Path, kind: str, column: str, shift: Any, match: str
) -> None:
    record_id, symbol, row = _trade_of(world, kind)
    series = _tampered(world, tmp_path, record_id, symbol, row, column, shift)

    with pytest.raises(scan.ScanError, match=match) as caught:
        series(record_id, _timeframe_of(record_id))

    _no_figure(str(caught.value), f"{record_id} {symbol}")
    assert f"{record_id} {symbol}" in str(caught.value)


def test_a_stop_exit_moved_one_bar_on_is_refused_because_a_level_was_touched_before_it(
    world: World, tmp_path: Path
) -> None:
    record_id, symbol, row = _trade_of(world, "stop", spare_bars=1)
    series = _tampered(world, tmp_path, record_id, symbol, row, "exitIdx", lambda v: v + 1)

    with pytest.raises(scan.ScanError, match="a level is touched before the exit bar of a trade") as caught:
        series(record_id, _timeframe_of(record_id))

    _no_figure(str(caught.value), f"{record_id} {symbol}")


def test_a_changed_funding_row_and_a_changed_covered_flag_make_the_builder_raise(world: World, tmp_path: Path) -> None:
    record_id, symbol, row = _trade_of(world, "signal")
    series = _tampered(world, tmp_path, record_id, symbol, row, "fundingPaid", lambda v: v + 0.01)
    with pytest.raises(scan.ScanError, match="funding: ") as caught:
        series(record_id, _timeframe_of(record_id))
    assert "\n" not in str(caught.value) and f"{record_id} {symbol}" in str(caught.value)

    flipped = _tampered(world, tmp_path / "second", record_id, symbol, row, "covered", lambda v: not v)
    with pytest.raises(scan.ScanError, match="other `covered` flags"):
        flipped(record_id, _timeframe_of(record_id))


def test_a_changed_entry_or_exit_time_makes_the_builder_raise(world: World, tmp_path: Path) -> None:
    record_id, symbol, row = _trade_of(world, "signal")
    series = _tampered(world, tmp_path, record_id, symbol, row, "entryTime", lambda v: v + HOUR_MS)
    with pytest.raises(scan.ScanError, match="an entryTime is not the open of its entry bar"):
        series(record_id, _timeframe_of(record_id))
    series = _tampered(world, tmp_path / "second", record_id, symbol, row, "exitTime", lambda v: v + HOUR_MS)
    with pytest.raises(scan.ScanError, match="an exitTime is not the open of its exit bar"):
        series(record_id, _timeframe_of(record_id))


def test_a_changed_daily_figure_makes_the_builder_raise_naming_the_column(world: World, tmp_path: Path) -> None:
    record_id = ALL_IDS[0]
    for column in ("bars", "gross", "cost", "net"):
        run_dir = _copy_artifacts(world, tmp_path / column)
        path = run_dir / m.DAILY_FILE
        group = _group_of(path, record_id)

        def edit(g: int, table: pa.Table, column: str = column, group: int = group) -> pa.Table:
            if g != group:
                return table
            values = table.column(column).to_numpy(zero_copy_only=False).copy()
            values[10] += 1e-6 if column != "bars" else 1
            return _set_column(table, column, values)

        _rewrite(path, edit)

        with pytest.raises(
            scan.ScanError, match=rf"the daily {column} is not what the trades and the bars rebuild"
        ) as c:
            _series(world, run_dir)(record_id, _timeframe_of(record_id))
        assert "\n" not in str(c.value)


def test_a_baseline_whose_daily_rows_are_changed_or_whose_trade_carries_a_level_is_refused(
    world: World, tmp_path: Path
) -> None:
    run_dir = _copy_artifacts(world, tmp_path)
    path = run_dir / m.DAILY_FILE
    group = _group_of(path, "t1-baseline-1h")

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        values = table.column("net").to_numpy(zero_copy_only=False).copy()
        values[0] += 0.001
        return _set_column(table, "net", values)

    _rewrite(path, edit)
    with pytest.raises(scan.ScanError, match="the daily net is not what the trades and the bars rebuild"):
        _series(world, run_dir)("t1-baseline-1h", "1h")

    series = _tampered(world, tmp_path / "second", "t1-baseline-1h", "BTCUSDT", 0, "unit", lambda v: 1.5)
    with pytest.raises(scan.ScanError, match="carries a unit or a level"):
        series("t1-baseline-1h", "1h")


def test_a_trades_file_with_a_weight_column_or_other_columns_is_refused(world: World, tmp_path: Path) -> None:
    for name, drop in (("weight", False), ("w", False), ("fundingPaid", True)):
        run_dir = _copy_artifacts(world, tmp_path / name)
        path = run_dir / m.TRADES_FILE
        source = pq.ParquetFile(path)
        tables = [source.read_row_group(g) for g in range(source.metadata.num_row_groups)]
        path.unlink()
        with pq.ParquetWriter(
            path,
            tables[0].drop_columns([name]).schema
            if drop
            else tables[0].append_column(name, pa.array(np.ones(len(tables[0])))).schema,
        ) as writer:
            for table in tables:
                writer.write_table(
                    table.drop_columns([name]) if drop else table.append_column(name, pa.array(np.ones(len(table))))
                )

        with pytest.raises(
            scan.ScanError, match="holds a weight column" if not drop else "other columns than the schema"
        ):
            _series(world, run_dir)


def test_a_missing_artifact_and_daily_rows_for_a_line_with_no_figure_are_refused(world: World, tmp_path: Path) -> None:
    run_dir = _copy_artifacts(world, tmp_path)
    (run_dir / m.TRADES_FILE).unlink()
    with pytest.raises(scan.ScanError, match="an artifact of the run is unreadable"):
        _series(world, run_dir)

    rows = {k: v for k, v in world.rows.items() if k != ALL_IDS[0]}
    with pytest.raises(scan.ScanError, match="gives no figure, and none for 0"):
        scan_t1.series_reader(world.run_dir, world.market, rows)
    with pytest.raises(scan.ScanError, match="and none for 1 line"):
        scan_t1.series_reader(
            world.run_dir, world.market, {**world.rows, "t1-tsm30-t10-1d-f-d0": world.rows[ALL_IDS[0]]}
        )


def test_coins_that_are_not_the_coins_of_the_reloaded_market_are_refused(world: World) -> None:
    short = scan.Market(
        bars={tf: {s: f for s, f in frames.items() if s != "BTCUSDT"} for tf, frames in world.market.bars.items()},
        costs=world.market.costs,
        funding={s: f for s, f in world.market.funding.items() if s != "BTCUSDT"},
        hour_span=world.market.hour_span,
    )

    with pytest.raises(scan.ScanError, match="the coins of .* are not the coins of the reloaded market"):
        _series(world, market=short)(ALL_IDS[0], _timeframe_of(ALL_IDS[0]))


# 6. Reading a run through the scan: a planted regime, run once through the runner

E2E_START_MS = (1_620_000_000_000 // (24 * HOUR_MS)) * 24 * HOUR_MS  # 2021-05-03 00:00 UTC, about 3.7 years of bars
E2E_DRAWS = 200
PLANTED = "t1-ma10-50-sig-1d-f-d0"
PLAIN = "t1-tsm30-t10-1d-f-d0"
E2E_LINES = (Cell("ma10-50", "sig", "1d", "f", 0), Cell("ma10-50", "sig", "1d", "f", 1)) + (
    Cell("tsm30", "t10", "1d", "f", 0),
    Cell("tsm30", "t10", "1d", "f", 1),
)
E2E_EXTRA = ("t1-baseline-1h", "t1-baseline-4h")


def _planted_hourly(seed: int, price: float, count: int) -> pd.DataFrame:
    """Hourly bars whose daily drift follows a persistent regime (an AR(1) of 0.97 with a daily step of 0.0012 over a
    daily noise of about 0.02): a trend rule that follows it earns, a rule on a short lookback does not."""
    rng = np.random.default_rng(seed)
    days = count // 24 + 1
    drift = np.zeros(days)
    for day in range(1, days):
        drift[day] = 0.97 * drift[day - 1] + rng.normal(0.0, 0.0012)
    returns = np.repeat(drift, 24)[:count] / 24 + rng.normal(0.0, 0.004, count)
    close = price * np.exp(np.cumsum(returns))
    opens = np.concatenate(([price], close[:-1]))
    frame = bt.hourly(seed, price, count, E2E_START_MS)
    frame["open"], frame["close"] = opens, close
    frame["high"] = np.maximum(opens, close) * np.exp(np.abs(rng.normal(0.0, 0.001, count)))
    frame["low"] = np.minimum(opens, close) * np.exp(-np.abs(rng.normal(0.0, 0.001, count)))
    return frame


@pytest.fixture(scope="module")
def planted_run(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, runner.RunRecord, dict[str, Any]]:
    """The cut T1 study (a trend cell and a short-lookback cell, each with its delay arm, and the three baselines) run
    once through the runner on ten coins of hourly bars from 2021-05-03 to 2024-12-31, with funding to the end."""
    base = tmp_path_factory.mktemp("scan-t1-run")
    count = (EXPLORE_END_MS - E2E_START_MS) // HOUR_MS
    perp = {s: _planted_hourly(100 + i, 10.0 * (i + 1), count) for i, s in enumerate(m.SIGNAL_COINS)}
    first = ((E2E_START_MS + 7 * HOUR_MS) // (8 * HOUR_MS)) * 8 * HOUR_MS
    settlements = bt.settle_rows(first, (EXPLORE_END_MS - 8 * HOUR_MS - first) // (8 * HOUR_MS) + 1)
    paths = bt.make_world(base, perp, funding={symbol: settlements for symbol in perp})
    config = st.config_of(paths)
    revision = base / "REVISION"
    revision.write_text(st.COMMIT + "\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(m, "TRIAL_LINES", list(E2E_LINES))
        patch.setattr(m, "DRAWS", E2E_DRAWS)
        patch.setattr(m, "SIGN_DRAWS", E2E_DRAWS)
        patch.delenv(m.WORKERS_ENV, raising=False)
        record = runner.run_study(
            m,
            LOGGED,
            config,
            base / "out",
            revision_file=revision,
            now=lambda: datetime(2026, 12, 4, 11, 0, tzinfo=UTC),
        )
    return base / "out", record, config


def _cut_spec() -> scan.StudySpec:
    """The T1 entry cut to the two cells of the fixture run: 2 cells, 2 arms, the baseline of their timeframe and the
    two baselines of the others, 7 records in all."""
    full = scan.STUDIES[STUDY]
    cells = tuple(cell for cell in full.cells if cell.record_id in (PLANTED, PLAIN))
    spec = dataclasses.replace(full, planned_cells=7, cells=cells, extra_charged_ids=E2E_EXTRA)
    assert len(spec.charged_ids) == spec.planned_cells == 7
    return spec


@pytest.fixture
def cut_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan, "STUDIES", {STUDY: _cut_spec()})
    monkeypatch.setattr(scan, "PLANNED_BRIEFS", {})
    monkeypatch.setattr(scan, "RESAMPLES", FAST_RESAMPLES)


@pytest.fixture
def root(planted_run: Any, tmp_path: Path, cut_registry: None) -> Path:
    """A fresh copy of the run's output root, with the config file copied into the run folder (the report of a T1 run
    prints no config, see `scan_t1.config_of`)."""
    target = tmp_path / "out"
    shutil.copytree(planted_run[0], target)
    (run_dir,) = (target / "runs" / LOGGED).iterdir()
    (run_dir / scan_t1.CONFIG_FILE).write_text(json.dumps(planted_run[2]), encoding="utf-8")
    return target


def _run_dir(root: Path) -> Path:
    (path,) = (root / "runs" / LOGGED).iterdir()
    return path


def test_a_scan_of_a_t1_run_names_the_planted_cell_and_not_the_plain_one(root: Path) -> None:
    paths = scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    text = paths[1].read_text(encoding="utf-8")
    assert [p.name for p in paths] == ["scan.json", "scan.md"] and paths[0].parent == root / "scans" / STUDY
    cells = {cell["recordId"]: cell for cell in record["cells"]}
    planted, plain = cells[PLANTED], cells[PLAIN]
    assert planted["status"] == plain["status"] == "eligible"
    assert {number: item["outcome"] for number, item in planted["items"].items()} == {
        "1": "pass",
        "2": "pass",
        "3": "pass",
        "4": "pass",
        "5": "pass",
        "6": "pass",
        "7": "n/a",
    }
    assert planted["qualifies"] is True and plain["qualifies"] is False
    assert plain["items"]["1"]["outcome"] == "fail" and plain["items"]["6"]["outcome"] == "fail"
    assert [entry["recordId"] for entry in record["qualifying"]] == [PLANTED]
    assert record["nominee"]["recordId"] == PLANTED and f"Nominated for a sealed read: {PLANTED}" in text
    assert planted["delayArm"] == "t1-ma10-50-sig-1d-f-d1" and planted["baseline"] == "t1-baseline-1d"
    assert planted["series"]["heldCoinDays"] > 0 and planted["series"]["uncoveredCoinDays"] == 0
    assert planted["series"]["coins"] == 10 and planted["baselineSeries"]["heldCoinDays"] > 0
    assert planted["series"]["firstDay"] == "2021-05-03" and planted["series"]["lastDay"] == "2024-12-31"
    assert record["counts"] == {"cells": 2, "excluded": 0, "ineligible": 0, "eligible": 2, "qualifying": 1}
    assert (
        record["trials"]["plannedInRegistry"] == {STUDY: 7} and record["trials"]["plannedInBriefsNotRegistered"] == {}
    )
    assert record["loggedStudy"] == LOGGED and record["fitted"] is False


def test_the_scan_record_of_t1_has_the_fields_of_the_record_of_m1(root: Path) -> None:
    paths = scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))

    assert list(record) == [
        "mark",
        "study",
        "loggedStudy",
        "runId",
        "commit",
        "configHash",
        "firstRun",
        "replacement",
        "artifactHashes",
        "datasetFingerprints",
        "fundingFrame",
        "fundingRowChecks",
        "trials",
        "programCount",
        "programCountNote",
        "seed",
        "resamples",
        "time",
        "cells",
        "qualifying",
        "nominee",
        "counts",
        "fitted",
        "statement",
    ]
    assert [a["path"] for a in record["artifactHashes"]["firstRun"]] == list(m.ARTIFACT_FILES)
    assert len(record["fundingRowChecks"]) == 10
    assert set(record["cells"][0]) >= {"recordId", "delayArm", "baseline", "series", "delayArmSeries", "items"}
    assert record["nominee"]["power"]["days"] == scan.SEALED_DAYS


def test_a_cell_with_a_figure_and_no_p_sign_reads_n_a_as_in_m1_and_is_not_failed_for_it(root: Path) -> None:
    rows = [json.loads(line) for line in (root / runlog.RUNS_FILE).read_text(encoding="utf-8").splitlines()]
    for row in rows:
        if row["recordId"] == PLANTED:
            del row["figures"][0]["extra"]["pSign"]
    (root / runlog.RUNS_FILE).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    run_dir = _run_dir(root)
    result = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    result["rows"] = rows
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(result), encoding="utf-8")

    paths = scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)

    record = json.loads(paths[0].read_text(encoding="utf-8"))
    planted = next(cell for cell in record["cells"] if cell["recordId"] == PLANTED)
    assert planted["items"]["5"]["outcome"] == "n/a"
    assert planted["qualifies"] is True and record["nominee"]["recordId"] == PLANTED


def test_a_run_with_a_row_that_is_not_ok_yields_no_cell(root: Path) -> None:
    rows = [json.loads(line) for line in (root / runlog.RUNS_FILE).read_text(encoding="utf-8").splitlines()]
    rows[1]["status"] = "failed"
    (root / runlog.RUNS_FILE).write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    assert scan.complete_runs(root, LOGGED) == []
    with pytest.raises(scan.ScanError, match="no run of t1_time_series"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)
    assert not (root / "scans").exists()


def test_the_t1_reader_never_reads_the_run_log_and_run_scan_picks_runs_through_complete_runs(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = ast.parse(Path(scan_t1.__file__).read_text(encoding="utf-8"))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)} | {
        node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
    }
    assert not names & {"RUNS_FILE", "INTENTS_FILE", "read_jsonl", "_read_log", "complete_runs", "_load_logs"}
    strings = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    assert not {"runs.jsonl", "intents.jsonl"} & strings

    calls: list[str] = []
    real = scan.complete_runs
    monkeypatch.setattr(scan, "complete_runs", lambda *a, **k: calls.append(a[1]) or real(*a, **k))
    scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)
    assert calls == [LOGGED]


def test_the_reader_opens_no_file_of_the_sealed_span_and_no_network_module() -> None:
    tree = ast.parse(Path(scan_t1.__file__).read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
    } | {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert not imported & {"socket", "urllib", "http", "requests", "subprocess", "ftplib"}
    assert EXPLORE_END_MS == int(datetime(2025, 1, 1, tzinfo=UTC).timestamp() * 1000)


def test_the_scan_refuses_a_hash_that_does_not_match_and_names_the_artifact(root: Path) -> None:
    run_dir = _run_dir(root)
    with open(run_dir / m.TRADES_FILE, "ab") as handle:
        handle.write(b"x")

    with pytest.raises(scan.ScanError, match=r"artifact trades\.parquet of run .* does not match its hash"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)


def test_verify_artifacts_of_t1_agrees_with_the_scan_where_both_apply_and_adds_the_weight_refusal(root: Path) -> None:
    run_dir = _run_dir(root)
    (pick,) = scan.complete_runs(root, LOGGED)

    checked = scan_t1.verify_artifacts(run_dir, pick)

    assert [entry["path"] for entry in checked] == list(m.ARTIFACT_FILES)
    assert scan.verify_artifacts(run_dir, pick) == checked  # the same files, the same hashes, the same order

    payload = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    with open(run_dir / m.DAILY_FILE, "ab") as handle:
        handle.write(b"x")
    for check in (scan.verify_artifacts, scan_t1.verify_artifacts):
        with pytest.raises(scan.ScanError, match=r"artifact daily\.parquet of run .* does not match its hash"):
            check(run_dir, pick)
    (run_dir / m.DAILY_FILE).unlink()
    for check in (scan.verify_artifacts, scan_t1.verify_artifacts):
        with pytest.raises(scan.ScanError, match=r"artifact daily\.parquet of run .* is missing"):
            check(run_dir, pick)
    payload["rows"] = payload["rows"][:-1]
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(payload), encoding="utf-8")
    for check in (scan.verify_artifacts, scan_t1.verify_artifacts):
        with pytest.raises(scan.ScanError, match="disagrees with the rows of run"):
            check(run_dir, pick)


def test_a_result_that_lists_only_one_of_the_two_artifacts_is_refused(root: Path) -> None:
    run_dir = _run_dir(root)
    (pick,) = scan.complete_runs(root, LOGGED)
    payload = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    payload["artifacts"] = [entry for entry in payload["artifacts"] if entry["path"] != m.TRADES_FILE]
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(scan.ScanError, match="lists no artifact trades.parquet"):
        scan_t1.verify_artifacts(run_dir, pick)


def test_a_trades_file_with_a_weight_column_is_refused_by_verify_artifacts_when_its_hash_is_listed(
    root: Path,
) -> None:
    run_dir = _run_dir(root)
    (pick,) = scan.complete_runs(root, LOGGED)
    path = run_dir / m.TRADES_FILE
    source = pq.ParquetFile(path)
    tables = [
        source.read_row_group(g).append_column("weight", pa.array(np.ones(source.metadata.row_group(g).num_rows)))
        for g in range(source.metadata.num_row_groups)
    ]
    path.unlink()
    with pq.ParquetWriter(path, tables[0].schema) as writer:
        for table in tables:
            writer.write_table(table)
    payload = json.loads((run_dir / scan.RESULT_FILE).read_text(encoding="utf-8"))
    for entry in payload["artifacts"]:
        if entry["path"] == m.TRADES_FILE:
            entry["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (run_dir / scan.RESULT_FILE).write_text(json.dumps(payload), encoding="utf-8")

    scan.verify_artifacts(run_dir, pick)  # the scan's own check reads no schema
    with pytest.raises(scan.ScanError, match="holds a weight column"):
        scan_t1.verify_artifacts(run_dir, pick)


def test_a_run_that_plans_other_records_than_the_registry_is_refused(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = dataclasses.replace(scan.STUDIES[STUDY], extra_charged_ids=())
    monkeypatch.setattr(scan, "STUDIES", {STUDY: dataclasses.replace(spec, planned_cells=5)})

    with pytest.raises(scan.ScanError, match="planned 7 charged configurations"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_run_as_a_module_the_scan_catches_the_errors_of_the_t1_reader(
    root: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`python -m sandbox.scan` runs the file as `__main__` and the reader imports it again as `sandbox.scan`: the
    error of the reader must still be the one `main` catches."""
    run_dir = _run_dir(root)
    with open(run_dir / m.TRADES_FILE, "ab") as handle:
        handle.write(b"x")
    briefs = tmp_path / "briefs"
    briefs.mkdir()
    monkeypatch.setattr(
        "sys.argv",
        [
            "sandbox.scan",
            "--out-root",
            str(root),
            "--study",
            STUDY,
            "--program-count",
            "4500",
            "--briefs-dir",
            str(briefs),
        ],
    )

    with pytest.raises(SystemExit) as caught:
        runpy.run_module("sandbox.scan", run_name="__main__")

    captured = capsys.readouterr()
    assert caught.value.code == 2 and captured.out == ""
    assert captured.err.startswith("scan refused: artifact trades.parquet of run ")


def test_the_config_is_checked_against_the_run_hash_whatever_the_file_says(root: Path, planted_run: Any) -> None:
    run_dir = _run_dir(root)
    config = planted_run[2]

    assert scan.STUDIES[STUDY].config_of(run_dir) == config
    assert runner.config_hash(scan_t1.config_of(run_dir)) == planted_run[1].rows[0]["configHash"]

    (run_dir / scan_t1.CONFIG_FILE).write_text(json.dumps({**config, "declarationHash": "f" * 64}), encoding="utf-8")
    with pytest.raises(scan.ScanError, match="does not give its configHash"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)
    (run_dir / scan_t1.CONFIG_FILE).unlink()
    with pytest.raises(scan.ScanError, match="prints no config and .*config.json does not exist"):
        scan.run_scan(root, STUDY, 4_500, now=lambda: SCAN_NOW)


def test_the_cli_of_the_scan_names_a_reader_error_in_one_line(
    root: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    run_dir = _run_dir(root)
    with open(run_dir / m.TRADES_FILE, "ab") as handle:
        handle.write(b"x")
    briefs = tmp_path / "briefs"
    briefs.mkdir()

    code = scan.main(
        ["--out-root", str(root), "--study", STUDY, "--program-count", "4500", "--briefs-dir", str(briefs)]
    )

    captured = capsys.readouterr()
    assert code == 2 and captured.out == ""
    assert captured.err.startswith("scan refused: artifact trades.parquet of run ") and captured.err.count("\n") == 1
