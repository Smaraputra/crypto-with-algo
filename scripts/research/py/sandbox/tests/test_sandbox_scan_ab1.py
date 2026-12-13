"""Tests for sandbox.scan_ab1, the reader that rebuilds the series of an AB1 run for the scan (build brief 37i). They
need no registry entry: the registry level is in `test_sandbox_scan_ab1_registry.py`.

SANDBOX, exploration, no claim. Synthetic data only. Two worlds. The first is ten coins of the study's own synthetic
panel (`timing_market`, with the intrabar profile of every bar), scored by the study's own code and written by its own
artifact writer: the builder is checked against an independent rebuild from the engine's per-bar arrays, against
`scan.build_series` for the baselines, and against deliberately broken artifacts. The exit recheck itself is T1's
function, imported unchanged by `scan_t1`, and its own tests are T1's (`test_sandbox_scan_t1.py`). The second is ten
coins of seeded minutes in fake pull folders, which `load` is compared against AB1's own loader on. Every bar and
funding row of every fixture lies before 2025-01-01.

Seeds: 37,900 to 37,999 only, each written out as a literal (no seed is ever the result of an arithmetic operation), and
no registered or reserved seed of AB1 is passed to anything that draws. A config that only passes through
`study.parse_config` may hold the declared seeds as values. The map:

    37,900            the panel of the first world
    37,910 to 37,919  the ten coins of the world of pulled folders
    37,920 to 37,929  the planted world of the registry file
    37,930 to 37,949  the registry file's case seed and its module and sign seeds
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import re
import shutil
import textwrap
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import test_sandbox_ab1_study as part1
import test_sandbox_checks_ab1_stage0 as s0
import test_sandbox_t1_bars as bt

from sandbox import EXPLORE_END_MS, ab1_declaration, pulls, scan, scan_ab1, scan_t1, t1_cells
from sandbox.bars import DAY_MS, INTERVAL_MS
from sandbox.measures import HOUR_MS, baseline_episodes, rule_trades
from sandbox.studies import ab1_absorption_retest as m
from sandbox.studies import t1_time_series as t1_study

Cell = ab1_declaration.Cell
TIMEFRAMES = ("1h", "4h", "1d")
SCORED_TIMEFRAMES = ("1h", "4h")
DAYS = 90
WORLD_SEED = 37_900
MINUTE_SEEDS = (37_910, 37_911, 37_912, 37_913, 37_914, 37_915, 37_916, 37_917, 37_918, 37_919)

# Lines of every entry family and every exit, both delay arms, at 1h and at 4h (the 1d bars of this world hold 90 days).
# The time exits and the stop and target exits give the exit kinds time, stop and target, the trailing exit gives trail,
# and a line with no time exit leaves trades marked open at the end of the data. AB1 has no signal exit.
BASE_LINES = (
    ("fp20", "s2tp4", 0),  # stop and target
    ("fp20", "s2tp4", 1),  # the delay arm
    ("fp20", "t10", 0),  # time stop
    ("fp20", "tr2", 0),  # trailing stop
    ("fp20", "s2t40", 1),  # stop and time, the delay arm
    ("fp55", "tr2", 1),
    ("rt20", "t10", 0),
    ("rt20", "s2tp4", 1),
    ("abs20", "tr2", 0),  # a flow entry: it reads the profiles
    ("exh20", "t10", 1),
)
FLOW_PREFIXES = ("ab1-abs", "ab1-exh")


def _lines(timeframe: str) -> list[Any]:
    return [Cell(entry, exit_id, timeframe, "f", delay) for entry, exit_id, delay in BASE_LINES]


# 1. World A: ten coins, scored and written by the study


def _funding_frame(first_open: int) -> pd.DataFrame:
    """Settlements every 8 hours from one interval before the first bar to well past the last, one millisecond late."""
    start = first_open // (8 * HOUR_MS) * (8 * HOUR_MS) - 8 * HOUR_MS
    rows = bt.settle_rows(start, DAYS * 3 + 10)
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
    profiles: dict[str, dict[str, Any]]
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
    frames, profiles, _ = m.timing_market(DAYS, WORLD_SEED)
    funding = {symbol: _funding_frame(int(frame["openTime"].iloc[0])) for symbol, frame in frames["1h"].items()}
    basis = m.Basis(frames=frames, funding=funding, costs={s: m.cost_of(s) for s in m.SIGNAL_COINS})
    scored: list[m.Scored] = []
    for timeframe in SCORED_TIMEFRAMES:
        found, _, _ = m.score_timeframe(basis, profiles[timeframe], timeframe, _lines(timeframe))
        scored.extend(found)
    run_dir = tmp_path_factory.mktemp("scan-ab1-artifacts")
    m.write_artifacts(scored, basis, run_dir)
    ids = tuple(line.record_id for line in scored)
    return World(frames, profiles, funding, basis, _market_of(frames, funding), run_dir, _rows_of(ids), ids)


def _series(world: World, run_dir: Path | None = None, market: scan.Market | None = None) -> scan_ab1.LineSeries:
    return scan_ab1.series_reader(run_dir or world.run_dir, market or world.market, world.rows)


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
    prep = m.prepare(
        world.frames[timeframe],
        timeframe,
        world.basis.costs,
        world.funding,
        profiles_by_symbol=world.profiles[timeframe],
    )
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
            cell = ab1_declaration.parse_cell_id(record_id)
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
                flip=False,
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


def test_the_world_holds_every_kind_of_exit_of_ab1_and_trades_marked_open(world: World) -> None:
    cell_kinds: set[str] = set()
    control_kinds: set[str] = set()
    for record_id in world.record_ids:
        table = pq.read_table(world.run_dir / m.TRADES_FILE, filters=[("recordId", "=", record_id)])
        kinds = set(table.column("exitKind").to_pylist())
        if m.traits_of(record_id).control:
            control_kinds |= kinds
        else:
            cell_kinds |= kinds
    # AB1 has no signal exit: its cells end by time, stop, target, trail or the end of the data. The baseline's trades
    # end by a signal or the end of the data.
    assert cell_kinds == set(t1_cells.EXIT_KINDS) - {t1_cells.KIND_SIGNAL}
    assert control_kinds <= {t1_cells.KIND_SIGNAL, t1_cells.KIND_END}


ALL_IDS = tuple(
    ab1_declaration.cell_id(Cell(entry, exit_id, tf, "f", delay))
    for tf in SCORED_TIMEFRAMES
    for entry, exit_id, delay in BASE_LINES
) + tuple(ab1_declaration.BASELINE_ID_FORM.format(tf=tf) for tf in SCORED_TIMEFRAMES)


@pytest.mark.parametrize("record_id", ALL_IDS)
def test_the_builder_reproduces_the_series_of_every_line(world: World, record_id: str) -> None:
    expected = _expected(world, record_id)

    built = _series(world)(record_id, _timeframe_of(record_id))

    assert np.array_equal(built.days, expected["days"])
    assert np.allclose(built.values, expected["values"], rtol=1e-9, atol=1e-15)
    assert np.allclose(built.drift_free, expected["free"], rtol=1e-9, atol=1e-15)
    assert built.held_coin_days == expected["held"]
    if not record_id.startswith(FLOW_PREFIXES):  # a flow entry may have no trigger on a panel of this size
        assert built.held_coin_days > 0
    assert built.coins == tuple(sorted(m.SIGNAL_COINS)) and built.n_coins == 10 and built.has_series
    assert built.uncovered_coin_days == 0 and built.uncovered_by_kind == {"a": 0, "b": 0, "c": 0}
    assert built.funding_flags == {}


@pytest.mark.parametrize("timeframe", SCORED_TIMEFRAMES)
def test_a_baseline_is_what_the_scan_builds_for_m1_s_baseline_from_the_same_files(world: World, timeframe: str) -> None:
    """The baseline is M1's rule on the same bars. `scan.build_series` rebuilds M1's records with its own code: it must
    give the same series, which ties `m`, the bar close of the gaps, the cost and the funding days to the scan's own."""
    record_id = ab1_declaration.BASELINE_ID_FORM.format(tf=timeframe)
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


@pytest.mark.parametrize(("record_id", "end_pays_exit"), [("ab1-fp20-s2tp4-1h-f-d0", False), ("ab1-baseline-1h", True)])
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
    """Every coin has no settlement for three days from the twenty-first day of the panel, in the study's own basis
    too: the gap is counted on the days of held bars that it meets, once per coin and day."""
    first = int(world.frames["1h"][m.SIGNAL_COINS[0]]["openTime"].iloc[0])
    lo_ms = first + 20 * DAY_MS + 8 * HOUR_MS
    hi_ms = first + 23 * DAY_MS
    holed = {s: f[(f["time"] < lo_ms) | (f["time"] >= hi_ms)].reset_index(drop=True) for s, f in world.funding.items()}
    basis = m.Basis(frames=world.frames, funding=holed, costs=world.basis.costs)
    cell = Cell("fp20", "s2tp4", "1h", "f", 0)
    scored, _, _ = m.score_timeframe(basis, world.profiles["1h"], "1h", [cell])
    m.write_artifacts(scored, basis, tmp_path)
    market = _market_of(world.frames, holed)
    expected = 0
    prep = m.prepare(world.frames["1h"], "1h", world.basis.costs, None, profiles_by_symbol=world.profiles["1h"])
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
            flip=False,
        )
        gaps = scan.funding_gaps(holed[symbol], int(a.open_time[0]), int(a.open_time[-1]) + HOUR_MS)
        assert any(g.kind == "a" for g in gaps)
        close = a.open_time + HOUR_MS
        meets = np.zeros(len(a.open_time), dtype=bool)
        for g in gaps:
            meets |= (np.maximum(a.open_time + 1, g.first) <= np.minimum(close, g.last)) & run.held
        expected += len(np.unique(a.open_time[meets] // DAY_MS * DAY_MS))

    rid = ab1_declaration.cell_id(cell)
    built = scan_ab1.series_reader(tmp_path, market, _rows_of(tuple(line.record_id for line in scored)))(rid, "1h")

    assert expected > 0
    assert built.uncovered_coin_days == expected and built.uncovered_by_kind["a"] == expected
    assert built.uncovered_share == expected / built.held_coin_days


def test_funding_that_is_not_the_pull_s_makes_the_reconstruction_refuse(world: World) -> None:
    cut = {s: f.iloc[: len(f) // 2].reset_index(drop=True) for s, f in world.funding.items()}

    with pytest.raises(scan.ScanError, match="funding: "):
        _series(world, market=_market_of(world.frames, cut))("ab1-fp20-s2tp4-1h-f-d0", "1h")


def test_a_line_that_is_not_a_cell_or_a_baseline_has_no_series_and_a_timeframe_must_be_the_lines(world: World) -> None:
    with pytest.raises(scan.ScanError, match="the scan reads no series of x1-baseline-flat"):
        _series(world)("x1-baseline-flat", "1h")
    with pytest.raises(scan.ScanError, match="has no series on the timeframe 4h"):
        _series(world)("ab1-fp20-t10-1h-f-d0", "4h")


def test_a_t1_record_id_and_an_ab1_id_of_another_timeframe_have_no_series(world: World) -> None:
    for t1_id in ("t1-tsm30-t10-1h-f-d0", "t1-baseline-1h", "t1-don20-s2tp4-4h-f-d1"):
        with pytest.raises(scan.ScanError, match=f"the scan reads no series of {t1_id}"):
            _series(world)(t1_id, _timeframe_of("ab1-fp20-t10-1h-f-d0"))
    with pytest.raises(scan.ScanError, match="ab1-rt20-t10-4h-f-d0 has no series on the timeframe 1h"):
        _series(world)("ab1-rt20-t10-4h-f-d0", "1h")
    with pytest.raises(scan.ScanError, match="ab1-baseline-1h has no series on the timeframe 4h"):
        _series(world)("ab1-baseline-1h", "4h")


# 2. The module is T1's reader with AB1's ids: what it imports and what it overrides


def _method_text(function: Any, replacements: tuple[tuple[str, str], ...] = ()) -> str:
    """The code of a method with its docstring removed, as normalised source, then the replacements applied. Each
    replaced name must occur in it."""
    (node,) = ast.parse(textwrap.dedent(inspect.getsource(function))).body
    assert isinstance(node, ast.FunctionDef)
    body = node.body
    first = body[0]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
        node.body = body[1:]
    text = ast.unparse(node)
    for old, new in replacements:
        assert old in text, old
        text = text.replace(old, new)
    return text


def test_the_override_is_t1s_build_with_exactly_three_names_replaced() -> None:
    ab1_text = _method_text(
        scan_ab1.LineSeries._build,
        (
            ("study.traits_of", "t1.traits_of"),
            ("ab1_declaration.DeclarationError", "t1_declaration.DeclarationError"),
            ("ab1_declaration.parse_cell_id", "t1_declaration.parse_cell_id"),
        ),
    )

    t1_text = _method_text(scan_t1.LineSeries._build)

    assert ab1_text == t1_text
    assert "ab1" not in ab1_text
    assert scan_ab1.LineSeries._build is not scan_t1.LineSeries._build


def test_everything_else_of_t1_s_reader_is_imported_and_not_copied() -> None:
    assert scan_ab1.config_of is scan_t1.config_of
    assert scan_ab1.verify_artifacts is scan_t1.verify_artifacts
    assert scan_ab1.SCAN_LABEL == scan_t1.SCAN_LABEL == "perp"
    assert scan_ab1.LineSeries.__bases__ == (scan_t1.LineSeries,)
    assert {name for name, value in vars(scan_ab1.LineSeries).items() if inspect.isfunction(value)} == {"_build"}
    for name in ("_coin", "_bars_for", "_gaps_of", "_flags_of", "_table", "_groups", "__call__", "__init__"):
        assert getattr(scan_ab1.LineSeries, name) is getattr(scan_t1.LineSeries, name), name
    assert scan_ab1.LineSeries._coin is scan_t1.LineSeries._coin
    own = {
        name
        for name, value in vars(scan_ab1).items()
        if inspect.isfunction(value) and value.__module__ == scan_ab1.__name__
    }
    assert own == {"judged_rows", "load", "series_reader"}
    assert not {"recheck_exits", "_bars_of", "_held_bars"} & set(vars(scan_ab1))
    assert sorted(scan_ab1.__all__) == sorted(
        ["SCAN_LABEL", "LineSeries", "config_of", "judged_rows", "load", "series_reader", "verify_artifacts"]
    )


def test_the_module_names_no_selection_term() -> None:
    text = Path(scan_ab1.__file__).read_text(encoding="utf-8").lower()

    for term in ("dsr", "deflated", "threshold", "nominee", "qualif", "rank"):
        assert term not in text, term


# 3. Judged rows, the config and the market


def test_judged_rows_relabel_the_figure_keep_a_cell_with_none_and_drop_an_arm_or_control_with_none() -> None:
    figure = {"label": "perp", "net": 0.1, "p": 0.5, "extra": {"pSign": 0.2}}
    empty = {"label": "perp", "net": None, "p": None, "extra": {}}
    up, down = "ab1-fp20-t10-1h-f-d0", "ab1-rt55-s2t40-4h-f-d0"
    rows = {
        up: {"kind": "trial", "figures": [figure]},
        down: {"kind": "trial", "figures": [empty]},
        "ab1-fp20-t10-1h-f-d1": {"kind": "trial", "figures": [figure]},
        "ab1-rt55-s2t40-4h-f-d1": {"kind": "trial", "figures": [empty]},
        "ab1-baseline-1h": {"kind": "control", "figures": [{"label": "perp", "net": 0.0}]},
        "ab1-baseline-4h": {"kind": "control", "figures": [empty]},
    }

    judged = scan_ab1.judged_rows(rows)

    assert judged[up]["figures"] == [figure] and judged[up]["kind"] == "trial"
    assert judged[down]["figures"] == []  # a cell with no figure stays: the scan calls it ineligible
    assert "ab1-fp20-t10-1h-f-d1" in judged and "ab1-rt55-s2t40-4h-f-d1" not in judged
    assert "ab1-baseline-1h" in judged and "ab1-baseline-4h" not in judged
    assert rows[up]["figures"][0] is figure  # the run's rows are not changed


def test_the_cell_ids_of_the_reader_are_the_96_delay_zero_cells_of_the_declaration() -> None:
    rows = {
        ab1_declaration.cell_id(cell): {"figures": [{"label": "other", "net": None}]}
        for cell in ab1_declaration.trial_lines()
    }

    judged = scan_ab1.judged_rows(rows)

    assert set(judged) == {ab1_declaration.cell_id(cell) for cell in ab1_declaration.expand_cells()}
    assert len(judged) == ab1_declaration.N_CELLS == 96
    assert all(figures["figures"] == [] for figures in judged.values())


def test_a_figure_of_another_label_is_not_a_figure_and_pSign_stays_in_the_extra() -> None:
    other = {"label": "other", "net": 0.1}
    mine = {"label": "perp", "net": 0.2, "extra": {"pSign": 0.3}}

    judged = scan_ab1.judged_rows({"ab1-fp20-t10-1h-f-d0": {"figures": [other, mine]}})

    assert judged["ab1-fp20-t10-1h-f-d0"]["figures"] == [mine]
    assert judged["ab1-fp20-t10-1h-f-d0"]["figures"][0]["extra"]["pSign"] == 0.3


def test_the_config_comes_from_config_json_in_the_run_folder_unless_the_report_prints_one(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    with pytest.raises(scan.ScanError, match="prints no config and .*config.json does not exist"):
        scan_ab1.config_of(run_dir)
    (run_dir / scan_t1.CONFIG_FILE).write_text("{", encoding="utf-8")
    with pytest.raises(scan.ScanError, match="is unreadable"):
        scan_ab1.config_of(run_dir)
    (run_dir / scan_t1.CONFIG_FILE).write_text("[1]", encoding="utf-8")
    with pytest.raises(scan.ScanError, match="is not a JSON object"):
        scan_ab1.config_of(run_dir)
    (run_dir / scan_t1.CONFIG_FILE).write_text('{"a": 2}', encoding="utf-8")
    assert scan_ab1.config_of(run_dir) == {"a": 2}
    (run_dir / "report.md").write_text('# Run\n\n## Config\n\n```json\n{"a": 1}\n```\n', encoding="utf-8")
    assert scan_ab1.config_of(run_dir) == {"a": 1}


# 4. The loader: the bars and the funding of AB1's own loader, and no file of the minute pull


def _build_folders(root: Path) -> dict[str, Path]:
    """The five inputs of the study for ten coins and six days: hourly, daily and export bars that are the aggregate of
    the full minutes, and a `um-1m` pull that holds the minutes."""
    hourly: dict[str, pd.DataFrame] = {}
    files: list[s0.PullFile] = []
    for i, symbol in enumerate(m.SIGNAL_COINS):
        full = part1.world_minutes(MINUTE_SEEDS[i], 10.0 * (i + 1))
        hourly[symbol] = part1.aggregate(full, part1.HOUR)
        files.append(s0.PullFile(symbol, "2024-12", s0.kline_text(full, part1.MINUTE)))
    paths = bt.make_world(root, hourly)
    paths["um-1m"] = s0.write_pull(root / "minute-pull", "um-1m", files)
    return paths


@pytest.fixture(scope="module")
def folders(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return _build_folders(tmp_path_factory.mktemp("scan-ab1-folders"))


def _config_of(paths: dict[str, Path], **changes: Any) -> dict[str, Any]:
    """A config that only passes `study.parse_config`: the declared seeds as values, no declaration is rebuilt."""
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": ab1_declaration.MODULE_SEED,
        "sign_seed": ab1_declaration.SIGN_SEED,
        "datasets": [{"id": name, "path": str(paths[name]), "kind": kind} for name, kind in m.DATASET_KINDS.items()],
        "declarationHash": "f" * 64,
    }
    config.update(changes)
    return config


def test_load_reloads_the_treated_bars_the_funding_and_the_span_of_the_ten_coins(folders: dict[str, Path]) -> None:
    market = scan_ab1.load(_config_of(folders), {})

    assert set(market.bars) == set(TIMEFRAMES) and set(market.funding) == set(m.SIGNAL_COINS)
    for symbol in m.SIGNAL_COINS:
        frame = market.bars["1h"][symbol]
        assert int(frame["openTime"].iloc[-1]) + HOUR_MS <= EXPLORE_END_MS
        assert market.hour_span[symbol] == (int(frame["openTime"].iloc[0]), int(frame["openTime"].iloc[-1]) + HOUR_MS)
        assert market.costs["4h"][symbol] == m.cost_of(symbol)
        assert int(market.funding[symbol]["time"].max()) < EXPLORE_END_MS
    assert all(set(market.bars[tf]) == set(m.SIGNAL_COINS) for tf in TIMEFRAMES)


def test_load_gives_the_bars_and_the_funding_of_ab1_s_own_loader(folders: dict[str, Path]) -> None:
    config = _config_of(folders)
    own = m.load_market({name: Path(folders[name]) for name in m.DATASET_KINDS})

    market = scan_ab1.load(config, {})

    assert list(own) == list(m.SIGNAL_COINS)
    for symbol in m.SIGNAL_COINS:
        for timeframe in TIMEFRAMES:
            pd.testing.assert_frame_equal(market.bars[timeframe][symbol], own[symbol].bars[timeframe].frame)
        pd.testing.assert_frame_equal(market.funding[symbol], own[symbol].funding)
        assert market.hour_span[symbol] == (
            int(own[symbol].bars["1h"].frame["openTime"].iloc[0]),
            int(own[symbol].bars["1h"].frame["openTime"].iloc[-1]) + HOUR_MS,
        )
        assert market.costs["1d"][symbol] == m.cost_of(symbol)


def test_load_never_opens_the_minute_pull(
    folders: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = tmp_path / "no-such-folder"
    config = _config_of({**folders, "um-1m": gone})
    opened: list[Path] = []
    real = pulls.open_pull

    def spy(directory: Any) -> Any:
        opened.append(Path(directory))
        return real(directory)

    monkeypatch.setattr(pulls, "open_pull", spy)

    market = scan_ab1.load(config, {})

    assert set(market.bars) == set(TIMEFRAMES)
    assert sorted(opened) == sorted(Path(folders[name]) for name in ("um-1h", "um-1d", "um-funding"))
    assert gone not in opened and not gone.exists()


def test_load_refuses_a_config_the_study_refuses_and_bars_or_funding_at_the_end_of_exploration(
    folders: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config_of(folders)
    with pytest.raises(scan.ScanError, match="the config of the AB1 run is refused by the study"):
        scan_ab1.load({**config, "seed": "x"}, {})
    with pytest.raises(scan.ScanError, match="the config of the AB1 run is refused by the study"):
        scan_ab1.load({k: v for k, v in config.items() if k != "datasets"}, {})

    real = t1_study.load_market({name: Path(folders[name]) for name in m.DATASET_KINDS})

    def late_bars(_: Any) -> Any:
        coin = real["BTCUSDT"]
        frame = coin.bars["1h"].frame
        extra = frame.iloc[[-1]].copy()
        extra["openTime"] = EXPLORE_END_MS
        late = dataclasses.replace(coin.bars["1h"], frame=pd.concat([frame, extra], ignore_index=True))
        return {**real, "BTCUSDT": dataclasses.replace(coin, bars={**coin.bars, "1h": late})}

    monkeypatch.setattr(t1_study, "load_market", late_bars)
    with pytest.raises(scan.ScanError, match="close after the end of exploration"):
        scan_ab1.load(config, {})

    def late_funding(_: Any) -> Any:
        coin = real["BTCUSDT"]
        rows = pd.concat(
            [coin.funding, pd.DataFrame({"time": [EXPLORE_END_MS], "rate": [0.0001], "intervalHours": [8.0]})],
            ignore_index=True,
        )
        return {**real, "BTCUSDT": dataclasses.replace(coin, funding=rows)}

    monkeypatch.setattr(t1_study, "load_market", late_funding)
    with pytest.raises(scan.ScanError, match="funding of BTCUSDT holds a row at or after the end of exploration"):
        scan_ab1.load(config, {})
    monkeypatch.setattr(t1_study, "load_market", lambda _: (_ for _ in ()).throw(ValueError("torn")))
    with pytest.raises(scan.ScanError, match="the AB1 market cannot be reloaded: ValueError: torn"):
        scan_ab1.load(config, {})


# 5. Tampering with the artifacts


def _rewrite(path: Path, edit: Any) -> None:
    """Rewrite a parquet file group by group (one group per line, as the study writes it)."""
    source = pq.ParquetFile(path)
    tables = [source.read_row_group(g) for g in range(source.metadata.num_row_groups)]
    schema = source.schema_arrow
    path.unlink()
    with pq.ParquetWriter(path, schema, compression=t1_study.PARQUET_COMPRESSION) as writer:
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
) -> scan_ab1.LineSeries:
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
    record_id, symbol, row = _trade_of(world, "time")
    series = _tampered(world, tmp_path, record_id, symbol, row, "fundingPaid", lambda v: v + 0.01)
    with pytest.raises(scan.ScanError, match="funding: ") as caught:
        series(record_id, _timeframe_of(record_id))
    assert "\n" not in str(caught.value) and f"{record_id} {symbol}" in str(caught.value)

    flipped = _tampered(world, tmp_path / "second", record_id, symbol, row, "covered", lambda v: not v)
    with pytest.raises(scan.ScanError, match="other `covered` flags"):
        flipped(record_id, _timeframe_of(record_id))


def test_a_changed_entry_or_exit_time_makes_the_builder_raise(world: World, tmp_path: Path) -> None:
    record_id, symbol, row = _trade_of(world, "time")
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
    group = _group_of(path, "ab1-baseline-1h")

    def edit(g: int, table: pa.Table) -> pa.Table:
        if g != group:
            return table
        values = table.column("net").to_numpy(zero_copy_only=False).copy()
        values[0] += 0.001
        return _set_column(table, "net", values)

    _rewrite(path, edit)
    with pytest.raises(scan.ScanError, match="the daily net is not what the trades and the bars rebuild"):
        _series(world, run_dir)("ab1-baseline-1h", "1h")

    series = _tampered(world, tmp_path / "second", "ab1-baseline-1h", "BTCUSDT", 0, "unit", lambda v: 1.5)
    with pytest.raises(scan.ScanError, match="carries a unit or a level"):
        series("ab1-baseline-1h", "1h")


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
        scan_ab1.series_reader(world.run_dir, world.market, rows)
    with pytest.raises(scan.ScanError, match="and none for 1 line"):
        scan_ab1.series_reader(
            world.run_dir, world.market, {**world.rows, "ab1-fp20-t10-1d-f-d0": world.rows[ALL_IDS[0]]}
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


# 6. Seeds


FORBIDDEN_NAMES = frozenset(
    {
        "MODULE_SEED",
        "SIGN_SEED",
        "CALIBRATION_SEED",
        "CASE_SEED",
        "STUDY_TIMING_SEED",
        "CALIBRATION_TIMING_SEED",
        "CALIBRATION_SMOKE_SEED",
    }
)
# The calls whose arguments are seeds: the generators, the checker and the helpers of the two files that seed one.
DRAWING_CALLS = frozenset(
    {
        "default_rng",
        "draw_stream",
        "check_all",
        "cases_for",
        "run_draws",
        "run_timing",
        "timing_market",
        "world_minutes",
        "hourly",
        "_planted_hourly",
        "_build_folders",
        "_build_planted_world",
    }
)


def _ints_of(node: ast.expr) -> list[int]:
    """The integers a module-level assignment names: one, or the elements of a tuple or a list."""
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return [node.value]
    if isinstance(node, (ast.Tuple, ast.List)):
        return [e.value for e in node.elts if isinstance(e, ast.Constant) and type(e.value) is int]
    return []


def _ints_in(node: ast.expr, constants: dict[str, list[int]]) -> list[int]:
    """Every integer inside an expression: the literals, and the integers that a module-level name holds."""
    found: list[int] = []
    for part in ast.walk(node):
        if isinstance(part, ast.Constant) and type(part.value) is int:
            found.append(part.value)
        elif isinstance(part, ast.Name):
            found.extend(constants.get(part.id, []))
    return found


def seed_problems(source: str, low: int, high: int) -> list[str]:
    """What the source names inside a call that draws: a registered seed name, an integer of 1,000 or more outside
    `low` to `high`, or arithmetic that holds such an integer. A module-level name that holds integers is resolved to
    them (a tuple of seeds is checked element by element)."""
    tree = ast.parse(source)
    constants: dict[str, list[int]] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            values = _ints_of(node.value)
            if values:
                constants[node.targets[0].id] = values
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)
    problems: list[str] = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        name = getattr(call.func, "attr", getattr(call.func, "id", ""))
        if name not in DRAWING_CALLS:
            continue
        for argument in [*call.args, *(keyword.value for keyword in call.keywords)]:
            for sub in ast.walk(argument):
                values: list[int] = []
                if isinstance(sub, ast.Attribute) and sub.attr in FORBIDDEN_NAMES:
                    problems.append(f"line {sub.lineno}: {sub.attr} in a call of {name}")
                if isinstance(sub, ast.Name):
                    if sub.id in FORBIDDEN_NAMES:
                        problems.append(f"line {sub.lineno}: {sub.id} in a call of {name}")
                    values = constants.get(sub.id, [])
                if isinstance(sub, ast.Constant) and type(sub.value) is int:
                    values = [sub.value]
                if isinstance(sub, ast.BinOp) and any(v >= 1_000 for v in _ints_in(sub, constants)):
                    problems.append(f"line {sub.lineno}: arithmetic on a seed in a call of {name}")
                for value in values:
                    if value < 1_000:
                        continue
                    if value in forbidden:
                        problems.append(f"line {sub.lineno}: a registered seed in a call of {name}")
                    elif not low <= value <= high:
                        problems.append(f"line {sub.lineno}: {value} is outside the seeds of the files, in {name}")
    return problems


def _int_literals(source: str) -> set[int]:
    return {
        node.value for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Constant) and type(node.value) is int
    }


def test_both_test_files_draw_on_their_own_seeds_only() -> None:
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)
    here = Path(__file__)

    for path in (here, here.with_name("test_sandbox_scan_ab1_registry.py")):
        source = path.read_text(encoding="utf-8")
        assert seed_problems(source, 37_900, 37_999) == [], path.name
        assert _int_literals(source).isdisjoint(forbidden), path.name
    # The scan itself sees a planted breach.
    assert seed_problems("np.random.default_rng(ab1_declaration.MODULE_SEED)", 37_900, 37_999) != []
    assert seed_problems(f"m.timing_market(5, {ab1_declaration.STUDY_TIMING_SEED})", 37_900, 37_999) != []
    assert seed_problems("world_minutes(37_910 + 1, 10.0)", 37_900, 37_999) != []
    assert seed_problems("SEEDS = (37_901, 38_000)\nworld_minutes(SEEDS[1], 10.0)", 37_900, 37_999) != []
    assert seed_problems(f"causality.check_all(cases, seed={ab1_declaration.MODULE_SEED})", 37_900, 37_999) != []
    assert seed_problems("SEEDS = (37_901, 37_902)\nworld_minutes(SEEDS[0], 10.0 * (3 + 1))", 37_900, 37_999) == []


def test_the_module_draws_nothing_and_holds_no_seed() -> None:
    source = Path(scan_ab1.__file__).read_text(encoding="utf-8")
    forbidden = set(ab1_declaration.OWN_SEEDS) | set(ab1_declaration.SEEDS_OF_OTHERS)

    assert seed_problems(source, 0, 0) == []
    assert _int_literals(source).isdisjoint(forbidden)
    assert not {"default_rng", "random", "seed"} & {
        node.attr for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Attribute)
    }
