"""Tests for sandbox.studies.t1_time_series, part 1: config, plan, look-ahead cases, the real pass and the preflight.

Synthetic data only: ten coins of seeded hourly bars in fake pull folders and a fake export in `tmp_path`, and bar
frames drawn in memory. No surrogate is drawn and no null is run: that is part 2.
"""

from __future__ import annotations

import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest
import test_sandbox_t1_bars as bt

from r4.costs import BINANCE_FUTURES_TAKER_FEE, COIN_SLIPPAGE_BPS
from sandbox import atlas, causality, measures, runner, t1_bars, t1_cells, t1_declaration, t1_signals
from sandbox.bars import INTERVAL_MS
from sandbox.studies import m1_atlas
from sandbox.studies import t1_time_series as m
from sandbox.t1_declaration import Cell

COMMIT = "b" * 40
FIXED_NOW = datetime(2026, 12, 4, 10, 0, 0, tzinfo=UTC)
SMALL_FLOOR = 20
HOUR = 3_600_000
DAY = 86_400_000
TIMEFRAMES = ("1h", "4h", "1d")


# 1. A world of ten coins, its config and its context


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("t1-study")
    perp = {s: bt.hourly(30 + i, 10.0 * (i + 1), bt.COUNT) for i, s in enumerate(m.SIGNAL_COINS)}
    paths = bt.make_world(root, perp)
    return {"paths": paths, "root": root, "perp": perp}


def datasets_of(paths: dict[str, Path]) -> list[dict[str, str]]:
    kinds = m.DATASET_KINDS
    return [{"id": name, "path": str(paths[name]), "kind": kind} for name, kind in kinds.items()]


def config_of(paths: dict[str, Path], declaration_hash: str | None = None, **changes: Any) -> dict[str, Any]:
    datasets = datasets_of(paths)
    if declaration_hash is None:
        _, declaration_hash = m.rebuild_declaration(runner.fingerprint(datasets))
    config: dict[str, Any] = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": t1_declaration.MODULE_SEED,
        "sign_seed": t1_declaration.SIGN_SEED,
        "datasets": datasets,
        "declarationHash": declaration_hash,
    }
    config.update(changes)
    return config


def context_of(config: dict[str, Any], run_dir: Path) -> runner.Context:
    return runner.Context(
        config=config,
        study="sandbox.studies.t1_time_series",
        commit=COMMIT,
        config_hash=runner.config_hash(config),
        datasets=tuple(runner.fingerprint(config["datasets"])),
        paths={entry["id"]: Path(entry["path"]) for entry in config["datasets"]},
        include_holdout_a=True,
        include_lockbox=True,
        seed=config["seed"],
        run_dir=run_dir,
    )


@pytest.fixture
def small_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    """The synthetic coins hold 44 days: lower the floor of bars per coin to 20 (one test keeps the real floor)."""
    monkeypatch.setattr(m, "MIN_COIN_BARS", SMALL_FLOOR)
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)


# 2. Config


def test_the_config_of_the_fixture_parses(world: dict[str, Any]) -> None:
    settings = m.parse_config(config_of(world["paths"]))

    assert settings.module_seed == 20261220
    assert settings.sign_seed == 20261221


@pytest.mark.parametrize("key", m.CONFIG_KEYS)
def test_a_missing_config_key_is_refused(world: dict[str, Any], key: str) -> None:
    config = config_of(world["paths"])
    del config[key]

    with pytest.raises(m.ConfigError, match="missing"):
        m.parse_config(config)


@pytest.mark.parametrize("extra", ["workers", "draws", "timeframes", "symbols", "calibration_seed"])
def test_an_unknown_config_key_is_refused_and_workers_come_from_the_environment_only(
    world: dict[str, Any], extra: str
) -> None:
    with pytest.raises(m.ConfigError, match="unknown"):
        m.parse_config(config_of(world["paths"], **{extra: 4}))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("seed", 20261221),
        ("seed", True),
        ("seed", 20261220.0),
        ("sign_seed", 20261220),
        ("sign_seed", None),
        ("include_holdout_a", False),
        ("include_lockbox", 1),
        ("declarationHash", "A" * 64),
        ("declarationHash", "a" * 63),
        ("declarationHash", 5),
    ],
)
def test_a_wrong_value_is_refused(world: dict[str, Any], key: str, value: Any) -> None:
    with pytest.raises(m.ConfigError):
        m.parse_config(config_of(world["paths"], declaration_hash="a" * 64, **{key: value}))


def test_the_datasets_must_be_the_four_of_the_grid_each_once(world: dict[str, Any]) -> None:
    good = datasets_of(world["paths"])
    for bad in (
        good[:-1],
        [*good, {"id": "spot-1h", "path": "/x", "kind": "sums"}],
        [*good[:-1], {**good[-1], "kind": "sums"}],
        [*good[:-1], {**good[-1], "id": "other"}],
        [*good[:3], good[0]],
        "not a list",
    ):
        with pytest.raises(m.ConfigError, match="datasets"):
            m.parse_config(config_of(world["paths"], declaration_hash="a" * 64, datasets=bad))


def test_the_worker_count_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    assert m.worker_count() == 1
    for text, expected in (("1", 1), ("3", 3), ("6", 6)):
        monkeypatch.setenv(m.WORKERS_ENV, text)
        assert m.worker_count() == expected
    for bad in ("0", "7", "03", "-1", "x", "", "2.0", " 2"):
        monkeypatch.setenv(m.WORKERS_ENV, bad)
        with pytest.raises(ValueError, match=m.WORKERS_ENV):
            m.worker_count()


# 3. Plan


def test_the_plan_declares_672_trial_lines_and_3_controls(
    world: dict[str, Any], tmp_path: Path, small_floor: None
) -> None:
    config = config_of(world["paths"])
    context = context_of(config, tmp_path / "run")

    planned = m.plan(context)

    runner.validate_plan(planned)
    ids = [item.record_id for item in planned]
    assert len(planned) == 675
    assert len(set(ids)) == 675
    kinds = [item.kind for item in planned]
    assert (kinds.count("trial"), kinds.count("control")) == (672, 3)
    assert ids[:672] == [t1_declaration.cell_id(line) for line in t1_declaration.trial_lines()]
    assert ids[672:] == ["t1-baseline-1h", "t1-baseline-4h", "t1-baseline-1d"]
    assert sum(item.configurations for item in planned) == 675
    assert all(item.input == "price-ohlcv" and item.universe == ",".join(sorted(m.SIGNAL_COINS)) for item in planned)
    horizons = {"1h": "1h", "4h": "4h-8h", "1d": "1d"}
    for item in planned:
        timeframe = item.record_id.split("-")[-1] if item.kind == "control" else item.record_id.split("-")[-3]
        assert item.horizon == horizons[timeframe]
        assert item.target == ("control" if item.kind == "control" else "direction")
        assert item.configurations == 1
    # One declaration hash: the config's, which the plan rebuilt and found equal.
    assert config["declarationHash"] == m.rebuild_declaration(context.datasets)[1]


def test_the_span_of_a_record_is_the_treated_bars_of_its_timeframe(
    world: dict[str, Any], tmp_path: Path, small_floor: None
) -> None:
    planned = {item.record_id: item for item in m.plan(context_of(config_of(world["paths"]), tmp_path / "run"))}
    market = m.load_market(world["paths"])

    for timeframe in TIMEFRAMES:
        frames = m.bars_of(market, timeframe)
        first = min(int(frame["openTime"].iloc[0]) for frame in frames.values())
        last = max(int(frame["openTime"].iloc[-1]) + INTERVAL_MS[timeframe] for frame in frames.values())
        assert planned[f"t1-baseline-{timeframe}"].span == (first, last)
        assert last <= bt.EXPLORE_END_MS
    # The fixture holds bars of 2025: the 1h span ends where exploration does, the rest was never read.
    assert planned["t1-baseline-1h"].span[1] == bt.EXPLORE_END_MS


def test_a_wrong_declaration_hash_is_refused_before_anything_is_read(
    world: dict[str, Any], tmp_path: Path, small_floor: None
) -> None:
    config = config_of(world["paths"], declaration_hash="0" * 64)

    with pytest.raises(m.ConfigError, match="differs from the rebuilt one"):
        m.plan(context_of(config, tmp_path / "run"))


def test_the_declaration_changes_with_the_data_it_names(world: dict[str, Any], tmp_path: Path) -> None:
    a = m.rebuild_declaration(runner.fingerprint(datasets_of(world["paths"])))[1]
    other = bt.make_world(tmp_path, {s: bt.hourly(99 + i, 5.0, bt.COUNT) for i, s in enumerate(m.SIGNAL_COINS)})
    b = m.rebuild_declaration(runner.fingerprint(datasets_of(other)))[1]

    assert a != b
    with pytest.raises(m.ConfigError, match="fingerprint"):
        m.rebuild_declaration([{"id": "um-1h", "sha256": "a" * 64}])


def test_a_bad_worker_count_is_refused_by_the_plan(
    world: dict[str, Any], tmp_path: Path, small_floor: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(m.WORKERS_ENV, "9")

    with pytest.raises(ValueError, match=m.WORKERS_ENV):
        m.plan(context_of(config_of(world["paths"]), tmp_path / "run"))


def test_a_coin_with_too_few_bars_is_refused_at_the_real_floor(
    world: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(m.WORKERS_ENV, raising=False)
    assert m.MIN_COIN_BARS == 250

    with pytest.raises(ValueError, match="fewer than 250 bars"):
        m.plan(context_of(config_of(world["paths"]), tmp_path / "run"))


def torn_world(root: Path) -> dict[str, Path]:
    """A world whose first coin holds two bars that the cell engine refuses (a low above the open and close, a high
    under them), the other nine are the clean coins of the module's world."""
    perp = {s: bt.hourly(30 + i, 10.0 * (i + 1), bt.COUNT) for i, s in enumerate(m.SIGNAL_COINS)}
    perp[m.SIGNAL_COINS[0]] = bt.tear(perp[m.SIGNAL_COINS[0]], low_up=[40], high_down=[90])
    return bt.make_world(root, perp)


def test_a_coin_with_a_bar_the_engine_refuses_is_refused_by_the_plan_before_anything_is_charged(
    tmp_path: Path, small_floor: None
) -> None:
    paths = torn_world(tmp_path / "world")

    with pytest.raises(m.ConfigError, match="1h") as raised:
        m.plan(context_of(config_of(paths), tmp_path / "run"))

    assert m.SIGNAL_COINS[0] in str(raised.value)
    assert all(symbol not in str(raised.value) for symbol in m.SIGNAL_COINS[1:])
    assert re.search(r"\d\.\d", str(raised.value)) is None  # no value of a bar
    assert not (tmp_path / "run").exists()  # nothing was written, so nothing was charged


def test_a_clean_panel_is_not_refused_for_a_bad_bar(world: dict[str, Any], tmp_path: Path, small_floor: None) -> None:
    market = m.load_market(world["paths"])

    assert all(coin.bars[tf].bad_bars == 0 for coin in market.values() for tf in TIMEFRAMES)
    assert len(m.plan(context_of(config_of(world["paths"]), tmp_path / "run"))) == 675


def test_a_dataset_folder_of_another_dataset_is_refused(world: dict[str, Any], tmp_path: Path) -> None:
    swapped = {**world["paths"], "um-1h": world["paths"]["um-1d"], "um-1d": world["paths"]["um-1h"]}

    with pytest.raises(ValueError, match="holds the dataset"):
        m.load_market(swapped)


# 4. Costs and the ten coins


def test_the_cost_of_a_side_is_the_taker_fee_plus_the_coin_slippage() -> None:
    assert set(m.SIGNAL_COINS) == set(COIN_SLIPPAGE_BPS)
    for symbol in m.SIGNAL_COINS:
        assert m.cost_of(symbol) == pytest.approx(BINANCE_FUTURES_TAKER_FEE + COIN_SLIPPAGE_BPS[symbol] / 10_000.0)
    assert m.cost_of("BTCUSDT") == pytest.approx(0.0005 + 0.0001)
    with pytest.raises(ValueError):
        m.cost_of("XYZUSDT")


# 5. Look-ahead cases


def test_the_causal_cases_are_one_per_entry_family_and_one_for_the_unit_and_the_position() -> None:
    cases = m.causal_cases()

    assert [case.name for case in cases] == [
        "t1-entry-ma10-50",
        "t1-entry-don20",
        "t1-entry-tsm30",
        "t1-entry-zs20-2",
        "t1-entry-rsi14-20",
        "t1-unit-and-position",
    ]
    assert causality.check_all(cases) == 6
    assert all(len(case.frame) == m.CASE_BARS for case in cases)


def test_the_position_case_has_trades_of_every_kind_it_can_have() -> None:
    case = m.causal_cases()[-1]

    out = case.build(case.frame)

    assert (out["exitCode"] > 0).sum() >= 5
    assert set(out.loc[out["exitCode"] > 0, "tradeSide"]) == {-1, 1}
    assert out["unit"].iloc[:19].isna().all()
    assert set(out["positionAtOpen"]) == {-1, 0, 1}


def test_a_deliberately_look_ahead_entry_rule_fails_the_causal_check(monkeypatch: pytest.MonkeyPatch) -> None:
    original = t1_signals.entry_state

    def peeking(entry_id: str, high: Any, low: Any, close: Any) -> t1_signals.EntryState:
        state = original(entry_id, high, low, close)
        ahead = np.append(state.long[1:], False)  # the condition of the NEXT bar
        return t1_signals.EntryState(
            state.defined, ahead, state.short, state.exit_long, state.exit_short, state.first_defined
        )

    monkeypatch.setattr(t1_signals, "entry_state", peeking)

    with pytest.raises(causality.CausalityError, match="look-ahead"):
        causality.check_all(m.causal_cases())


def test_a_unit_that_reads_the_next_bar_fails_the_causal_check(monkeypatch: pytest.MonkeyPatch) -> None:
    original = t1_signals.unit

    def peeking(high: Any, low: Any, close: Any) -> np.ndarray:
        unit = original(high, low, close)
        return np.append(unit[1:], unit[-1])

    monkeypatch.setattr(t1_signals, "unit", peeking)

    with pytest.raises(causality.CausalityError, match="t1-unit-and-position"):
        causality.check_all(m.causal_cases())


def _two_trades_on_one_bar(monkeypatch: pytest.MonkeyPatch, first_price: Any, second_price: float = 101.0) -> None:
    """Make `run_cell` return, for the position case, two completed trades that share the exit bar 10: a flip at bar 10
    (the first trade leaves at its open) and the new trade, stopped inside its own bar. `first_price` is a number or a
    function of the close array of the frame given."""

    def fake(open_: Any, high: Any, low: Any, close: Any, *args: Any, **kwargs: Any) -> Any:
        n = len(open_)
        price = first_price(close) if callable(first_price) else first_price
        trades = pd.DataFrame(
            {
                "exitKind": [t1_cells.KIND_SIGNAL, t1_cells.KIND_STOP],
                "exitIdx": [10, 10],
                "exitPrice": [price, second_price],
                "entryIdx": [3, 10],
                "entryPrice": [99.0, 100.0],
                "sign": [1, -1],
            }
        )
        return type("FakeRun", (), {"trades": trades, "position_at_open": np.zeros(n, dtype=np.int8)})()

    monkeypatch.setattr(t1_cells, "run_cell", fake)


def test_two_trades_that_complete_on_one_bar_are_both_in_its_row(monkeypatch: pytest.MonkeyPatch) -> None:
    frame = m.walk_frame(m.CASE_SEED, 60)
    _two_trades_on_one_bar(monkeypatch, 100.0)
    base = m._position_case_build(frame)
    _two_trades_on_one_bar(monkeypatch, 100.5)
    first_changed = m._position_case_build(frame)
    _two_trades_on_one_bar(monkeypatch, 100.0, 101.5)
    second_changed = m._position_case_build(frame)

    assert base["exitCount"].tolist() == [0] * 10 + [2] + [0] * 49
    assert base["exitCode"].iloc[10] != 0
    assert base["exitPrice"].iloc[:10].isna().all()
    # A change of either trade changes the row: no trade escapes the check.
    assert not first_changed.iloc[10].equals(base.iloc[10])
    assert not second_changed.iloc[10].equals(base.iloc[10])
    pd.testing.assert_frame_equal(first_changed.drop(index=10), base.drop(index=10))


def test_a_look_ahead_that_alters_only_the_first_of_two_trades_on_a_bar_is_caught(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frame = m.walk_frame(m.CASE_SEED, 120)
    case = causality.CausalCase(name="t1-two-trades", build=m._position_case_build, frame=frame)
    _two_trades_on_one_bar(monkeypatch, 100.0)
    assert causality.check_all([case]) == 1  # a causal first trade passes

    # The first trade's exit price reads the LAST close of the frame given, which a shorter frame does not have.
    _two_trades_on_one_bar(monkeypatch, lambda close: float(close[-1]))

    with pytest.raises(causality.CausalityError, match="t1-two-trades"):
        causality.check_all([case])


def test_the_four_seeds_of_t1_are_distinct() -> None:
    seeds = [t1_declaration.MODULE_SEED, t1_declaration.SIGN_SEED, t1_declaration.CALIBRATION_SEED, m.CASE_SEED]

    assert len(set(seeds)) == 4
    assert m.TIMING_SEED not in seeds
    assert [t1_declaration.MODULE_SEED, t1_declaration.SIGN_SEED, t1_declaration.CALIBRATION_SEED] == [
        20261220,
        20261221,
        20261222,
    ]
    assert m.CASE_SEED == 20261230


# 6. The real pass, against a plain loop


def panel(seed: int, n: int = 700, coins: int = 3) -> dict[str, pd.DataFrame]:
    out: dict[str, pd.DataFrame] = {}
    for i, symbol in enumerate(m.SIGNAL_COINS[:coins]):
        frame = m.walk_frame(seed + i, n)
        scale = 1.0 + 0.5 * i
        for name in ("open", "high", "low", "close"):
            frame[name] = frame[name] * scale
        out[symbol] = frame
    return out


def plain_cell(
    arrays: tuple[np.ndarray, ...],
    conditions: tuple[np.ndarray, ...],
    *,
    stop: float | None,
    target: float | None,
    trail: float | None,
    time: int | None,
    signal: bool,
    flip: bool,
    delay: int,
    cps: float,
) -> dict[str, Any]:
    """One cell as a plain loop over bars, written from the study brief ("Rules of one cell") and not from the engine.

    `arrays` are open, high, low, close and the unit `u` per bar. `conditions` are the fresh long and fresh short
    triggers and the signal exit conditions of a long and of a short. Returns the gross log return and the cost of
    every bar, the trades as (sign, entry bar, exit bar, kind) and the number of entries dropped.
    """
    o, h, lo, c, u = arrays
    fresh_long, fresh_short, exit_long, exit_short = conditions
    n = len(o)
    gross = [0.0] * n
    cost = [0.0] * n
    trades: list[tuple[int, int, int, str]] = []
    dropped = 0
    pos: dict[str, Any] | None = None
    pend_exit: int | None = None
    pend_entry: tuple[int, int, int] | None = None  # fill bar, sign, signal bar

    def leave(j: int, price: float, kind: str, pays: bool = True) -> None:
        nonlocal pos, pend_exit
        assert pos is not None
        if pays:
            cost[j] += cps
        trades.append((pos["sign"], pos["entry"], j, kind))
        pos = None
        pend_exit = None

    for j in range(n):
        if pos is not None and pend_exit == j:
            leave(j, o[j], "signal")
        if pos is not None and time is not None and pos["entry"] + time == j:
            leave(j, o[j], "time")
        if pend_entry is not None and pend_entry[0] == j:
            _, sign, signal_bar = pend_entry
            pos = {"sign": sign, "entry": j, "p0": o[j], "u": u[signal_bar], "best": o[j]}
            pend_entry = None
            cost[j] += cps
        if pos is not None:
            s, p0, unit = pos["sign"], pos["p0"], pos["u"]
            level = None
            kind = "stop"
            if stop is not None:
                level = p0 - s * stop * unit
            elif trail is not None:
                level = pos["best"] - s * trail * unit
                kind = "trail"
            fill = None
            if level is not None:
                gapped = j > pos["entry"] and (o[j] <= level if s == 1 else o[j] >= level)
                touched = lo[j] <= level if s == 1 else h[j] >= level
                if gapped:
                    fill = o[j]
                elif touched:
                    fill = level
            if fill is None and target is not None:
                goal = p0 + s * target * unit
                if (h[j] > goal) if s == 1 else (lo[j] < goal):
                    fill = goal
                    kind = "target"
            if fill is not None:
                gross[j] += s * math.log(fill / o[j])
                leave(j, fill, kind)
        if pos is not None:
            end = o[j + 1] if j + 1 < n else c[j]
            gross[j] += pos["sign"] * math.log(end / o[j])
        scheduled = False
        if signal and pos is not None and pend_exit is None:
            if exit_long[j] if pos["sign"] == 1 else exit_short[j]:
                pend_exit = j + 1 + delay
                scheduled = True
        if fresh_long[j] or fresh_short[j]:
            sign = 1 if fresh_long[j] else -1
            take = (pos is None and pend_entry is None) or (
                pos is not None and scheduled and flip and sign == -pos["sign"] and pend_entry is None
            )
            if take:
                if j + 1 + delay >= n:
                    dropped += 1
                pend_entry = (j + 1 + delay, sign, j)
        if j == n - 1 and pos is not None:
            leave(j, c[j], "end", pays=False)
        if pos is not None:
            pos["best"] = max(pos["best"], h[j]) if pos["sign"] == 1 else min(pos["best"], lo[j])
    return {"gross": gross, "cost": cost, "trades": trades, "dropped": dropped}


def plain_days(open_time: np.ndarray, values: list[float]) -> dict[int, float]:
    days: dict[int, float] = {}
    for t, v in zip(open_time.tolist(), values, strict=True):
        day = t // DAY * DAY
        days[day] = days.get(day, 0.0) + v
    return days


CELLS = (
    ("ma5-15", "t10", 0),
    ("ma5-15", "sig", 1),
    ("don10", "tr2", 0),
    ("zs10-1", "s2tp4", 1),
    ("rsi5-30", "s2sig", 0),
    ("don10", "s2t40", 1),
    ("tsm8", "tr4", 0),
    ("ma5-15", "s2sig", 0),
)


def test_score_real_equals_a_plain_bar_loop_for_a_cell_of_each_exit_kind() -> None:
    frames = panel(5)
    costs = {symbol: m.cost_of(symbol) for symbol in frames}
    lines = [Cell(entry, exit_id, "1h", "f", delay) for entry, exit_id, delay in CELLS]

    result = m.score_real(frames, "1h", costs, lines=lines, baseline=False)

    assert set(result) == {t1_declaration.cell_id(line) for line in lines}
    seen: set[str] = set()
    for line in lines:
        rule = t1_cells.exit_rule(line.exit)
        got = result[t1_declaration.cell_id(line)]
        gross_all: list[float] = []
        cost_all: list[float] = []
        dropped = 0
        for symbol, frame in frames.items():
            h, lo, c = (frame[name].to_numpy(dtype=np.float64) for name in ("high", "low", "close"))
            unit = t1_signals.unit(h, lo, c)
            state = t1_signals.with_unit(t1_signals.entry_state(line.entry, h, lo, c), unit)
            fresh_long, fresh_short = t1_signals.fresh(state)
            plain = plain_cell(
                (frame["open"].to_numpy(dtype=np.float64), h, lo, c, unit),
                (fresh_long, fresh_short, state.exit_long, state.exit_short),
                stop=rule.stop,
                target=rule.target,
                trail=rule.trail,
                time=rule.time,
                signal=rule.signal,
                flip=t1_cells.flips(line.entry),
                delay=line.delay,
                cps=costs[symbol],
            )
            theirs = got.trades[symbol]
            mine = [
                (int(s), int(e), int(x), str(k))
                for s, e, x, k in zip(
                    theirs["sign"], theirs["entryIdx"], theirs["exitIdx"], theirs["exitKind"], strict=True
                )
            ]
            assert mine == plain["trades"], f"{line.entry} {line.exit} {symbol}"
            seen.update(kind for _, _, _, kind in plain["trades"])
            open_time = frame["openTime"].to_numpy(dtype=np.int64)
            for column, values in (("gross", plain["gross"]), ("cost", plain["cost"])):
                days = plain_days(open_time, values)
                table = got.daily[symbol]
                assert table["day"].tolist() == sorted(days)
                np.testing.assert_allclose(
                    table[column].to_numpy(), [days[d] for d in sorted(days)], rtol=1e-10, atol=1e-14
                )
            gross_all += plain["gross"]
            cost_all += plain["cost"]
            dropped += plain["dropped"]
        total = sum(len(f) for f in frames.values())
        assert got.bars == total
        assert got.figure == pytest.approx((sum(gross_all) - sum(cost_all)) / total, rel=1e-10, abs=1e-14)
        assert got.gross == pytest.approx(sum(gross_all) / total, rel=1e-10, abs=1e-14)
        assert got.extras["droppedEntries"] == dropped
        assert got.extras["trades"] == sum(len(t) for t in got.trades.values())
    # The cells between them end by every kind of exit.
    assert {"time", "signal", "stop", "target", "trail", "end"} <= seen


def test_the_extras_of_a_line_add_up() -> None:
    frames = panel(6)
    costs = {symbol: m.cost_of(symbol) for symbol in frames}

    result = m.score_real(frames, "1h", costs, lines=[Cell("ma5-15", "s2tp4", "1h", "f", 0)], baseline=False)
    line = next(iter(result.values()))

    shares = [line.extras[f"exitShare_{kind}"] for kind in t1_cells.EXIT_KINDS]
    assert sum(shares) == pytest.approx(1.0)
    assert line.extras["openAtEnd"] == line.extras["exitShare_end"] * line.extras["trades"]
    assert line.extras["longNetPerBar"] + line.extras["shortNetPerBar"] == pytest.approx(line.figure)
    trade_nets = []
    for symbol, trades in line.trades.items():
        gross = trades["sign"].to_numpy(dtype=np.int64) * np.log(trades["exitPrice"] / trades["entryPrice"])
        pays = (trades["exitKind"] != "end").to_numpy(dtype=np.float64)
        trade_nets.append(gross - (1.0 + pays) * costs[symbol])
    all_nets = np.concatenate(trade_nets)
    assert line.extras["meanNetPerTrade"] == pytest.approx(float(all_nets.mean()))
    # Every bar's net is a trade's net: the per-trade nets add up to the per-bar nets over the whole line.
    assert float(all_nets.sum()) == pytest.approx(line.figure * line.bars, rel=1e-9)
    intrabar = sum(int(t["intrabar"].sum()) for t in line.trades.values())
    assert line.extras["stopPenaltyNetPerBar"] == pytest.approx(line.figure - 0.0005 * intrabar / line.bars)
    assert intrabar > 0
    assert all(v is None or math.isfinite(v) for v in line.extras.values())
    assert sum(float(t["bars"].sum()) for t in line.daily.values()) == line.bars
    assert [y[0] for y in line.years] == sorted({y[0] for y in line.years})
    assert sum(y[1] for y in line.years) == line.bars


def test_score_real_is_a_pure_function_of_its_frames() -> None:
    frames = panel(7)
    copies = {symbol: frame.copy(deep=True) for symbol, frame in frames.items()}
    costs = {symbol: m.cost_of(symbol) for symbol in frames}
    lines = [Cell("don10", "tr2", "1h", "f", 0), Cell("zs10-1", "s2tp4", "1h", "f", 1)]

    first = m.score_real(frames, "1h", costs, lines=lines)
    second = m.score_real(frames, "1h", costs, lines=lines)

    for symbol, frame in frames.items():
        pd.testing.assert_frame_equal(frame, copies[symbol], check_exact=True)
    assert list(first) == list(second)
    for key in first:
        assert first[key].figure == second[key].figure
        assert first[key].extras == second[key].extras
        for symbol in frames:
            pd.testing.assert_frame_equal(first[key].daily[symbol], second[key].daily[symbol], check_exact=True)
            pd.testing.assert_frame_equal(first[key].trades[symbol], second[key].trades[symbol], check_exact=True)


def test_the_default_lines_are_the_224_of_a_timeframe_and_the_baseline_and_all_are_planned_ids() -> None:
    frames = panel(8, n=420, coins=2)
    costs = {symbol: m.cost_of(symbol) for symbol in frames}

    result = m.score_real(frames, "4h", costs)

    expected = {t1_declaration.cell_id(c) for c in t1_declaration.trial_lines() if c.timeframe == "4h"}
    assert len(expected) == 224
    assert set(result) == expected | {"t1-baseline-4h"}
    assert result["t1-baseline-4h"].kind == "control"
    assert all(result[i].kind == "trial" for i in expected)
    # Every id is one of the plan's ids, and the plan has no id that a timeframe's pass does not give.
    assert set(result) <= {t1_declaration.cell_id(c) for c in t1_declaration.trial_lines()} | set(
        t1_declaration.control_ids()
    )


def test_a_line_with_no_trade_has_a_figure_of_zero_as_in_m1() -> None:
    n = 120
    flat = pd.DataFrame(
        {
            "openTime": 1_577_836_800_000 + np.arange(n, dtype=np.int64) * HOUR,
            "open": np.full(n, 100.0),
            "high": np.full(n, 101.0),
            "low": np.full(n, 99.0),
            "close": np.full(n, 100.0),
        }
    )
    frames = {"BTCUSDT": flat, "ETHUSDT": flat.copy()}
    costs = {symbol: m.cost_of(symbol) for symbol in frames}

    result = m.score_real(frames, "1h", costs, lines=[Cell("don20", "t10", "1h", "f", 0)], baseline=False)
    line = next(iter(result.values()))

    assert line.figure == 0.0
    assert line.bars == 2 * n
    assert line.extras["trades"] == 0.0
    assert line.extras["meanNetPerTrade"] is None
    assert line.extras["exitShare_stop"] is None
    # M1's own arithmetic for a rule with no trade: bar returns of zero, a pooled figure of zero over all the bars.
    empty, _ = measures.rule_trades(
        pd.DataFrame({"sign": [], "knownIdx": [], "endIdx": [], "complete": []}).astype(
            {"sign": "int64", "knownIdx": "int64", "endIdx": "int64", "complete": "bool"}
        ),
        flat,
        HOUR,
        mark_open_at_end=True,
    )
    pooled = atlas.pooled_per_bar([atlas.bar_returns(empty, flat, 0.0006)] * 2)
    assert pooled["net"] == line.figure
    assert pooled["bars"] == line.bars


def test_a_frame_that_is_not_a_bar_series_is_refused() -> None:
    frames = panel(9, n=100, coins=1)
    costs = {symbol: m.cost_of(symbol) for symbol in frames}
    reversed_frames = {s: f.iloc[::-1].reset_index(drop=True) for s, f in frames.items()}

    with pytest.raises(ValueError, match="strictly increasing"):
        m.score_real(reversed_frames, "1h", costs, baseline=False, lines=[])
    with pytest.raises(ValueError, match="costs_by_symbol"):
        m.score_real(frames, "1h", {}, baseline=False, lines=[])
    with pytest.raises(ValueError, match="timeframe"):
        m.score_real(frames, "1w", costs, baseline=False, lines=[])
    with pytest.raises(ValueError, match="missing the columns"):
        m.score_real({"BTCUSDT": frames["BTCUSDT"].drop(columns=["high"])}, "1h", costs, baseline=False, lines=[])
    prep = m.prepare(frames, "1h", costs)
    with pytest.raises(ValueError, match="is for 4h"):
        m.score_line(prep, Cell("don10", "t10", "4h", "f", 0))


# 7. Funding is in the extras and not in the tested figure


def funding_world() -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame], int, int]:
    """One coin of flat hourly bars. A long entry fires at the close of bar 30 and fills at the open of bar 31, and the
    stop (2 u) is touched inside bar 36, which opens above it. Settlements fall on the open of every bar, one ms
    late."""
    n = 80
    open_ = np.full(n, 100.0)
    high = np.full(n, 101.0)
    low = np.full(n, 99.0)
    close = np.full(n, 100.0)
    # Bar 30 closes at 102, above the close of bar 27: the 3-bar sign turns long. From bar 31 the price stays at 102.
    open_[30], high[30], low[30], close[30] = 100.0, 103.0, 99.0, 102.0
    open_[31:], high[31:], low[31:], close[31:] = 102.0, 103.0, 101.0, 102.0
    low[36] = 95.0  # touches the stop, then closes back at 102
    start = 1_577_836_800_000
    times = start + np.arange(n, dtype=np.int64) * HOUR
    frame = pd.DataFrame({"openTime": times, "open": open_, "high": high, "low": low, "close": close})
    rates = 1e-5 * (np.arange(n + 5) + 1.0)
    settle = pd.DataFrame(
        {
            "time": start + np.arange(n + 5, dtype=np.int64) * HOUR + 1,
            "rate": rates,
            "intervalHours": np.full(n + 5, 1.0),
        }
    )
    return {"BTCUSDT": frame}, {"BTCUSDT": settle}, 31, 36


def test_the_tested_figure_excludes_funding_and_the_extras_charge_the_settlements_held() -> None:
    frames, funding, entry, exit_bar = funding_world()
    costs = {"BTCUSDT": 0.0005}
    line = Cell("tsm3", "s2t40", "1h", "f", 0)

    without = m.score_real(frames, "1h", costs, lines=[line], baseline=False)[t1_declaration.cell_id(line)]
    with_funding = m.score_real(frames, "1h", costs, funding, lines=[line], baseline=False)[
        t1_declaration.cell_id(line)
    ]

    trades = with_funding.trades["BTCUSDT"]
    assert len(trades) == 1
    trade = trades.iloc[0]
    assert (trade["sign"], trade["entryIdx"], trade["exitIdx"], trade["exitKind"], bool(trade["intrabar"])) == (
        1,
        entry,
        exit_bar,
        "stop",
        True,
    )
    unit = float(trade["unit"])
    assert trade["exitPrice"] == pytest.approx(102.0 - 2.0 * unit)
    # The tested figure is the same with and without the funding rows.
    assert with_funding.figure == without.figure
    assert "fundingCovered" not in without.extras
    assert with_funding.extras["fundingCovered"] == 1.0
    # Held settlements: the opens of bars 32 to 36 (the entry's own open is not held, the open of bar 37 is the close
    # of the
    # exit bar and is not held either).
    rates = funding["BTCUSDT"]["rate"].to_numpy()
    paid = float(rates[entry + 1 : exit_bar + 1].sum())
    assert paid != pytest.approx(float(rates[entry + 1 : exit_bar + 2].sum()))
    assert paid != pytest.approx(float(rates[entry:exit_bar].sum()))
    net = math.log(float(trade["exitPrice"]) / 102.0) - 2 * 0.0005
    assert with_funding.extras["coveredNetPerTrade"] == pytest.approx(net)
    assert with_funding.extras["coveredNetPerTradeWithFunding"] == pytest.approx(net - paid)
    assert with_funding.extras["netWithCoveredFundingPerBar"] == pytest.approx(
        with_funding.figure - paid / with_funding.bars
    )


def test_a_trade_marked_open_at_the_end_is_charged_to_the_close_of_the_last_bar() -> None:
    frames, funding, entry, _ = funding_world()
    frame = frames["BTCUSDT"].copy()
    frame.loc[36, "low"] = 101.0  # no stop: the trade stays open to the end of the data
    costs = {"BTCUSDT": 0.0005}
    line = Cell("tsm3", "t40", "1h", "f", 0)
    n = len(frame)
    # t40 fills at bar 71: shorten the data so that it does not.
    short = frame.iloc[:60].reset_index(drop=True)

    result = m.score_real({"BTCUSDT": short}, "1h", costs, funding, lines=[line], baseline=False)
    got = result[t1_declaration.cell_id(line)]

    trade = got.trades["BTCUSDT"].iloc[0]
    assert trade["exitKind"] == "end" and bool(trade["markedOpen"])
    assert trade["exitIdx"] == 59
    assert n == 80
    rates = funding["BTCUSDT"]["rate"].to_numpy()
    paid = float(rates[entry + 1 : 60 + 1].sum())  # the settlement at the open of bar 60 is the close of the last bar
    net = math.log(float(trade["exitPrice"]) / float(trade["entryPrice"])) - 0.0005  # no exit cost at the end
    assert got.extras["coveredNetPerTradeWithFunding"] == pytest.approx(net - paid)


# 8. The baseline control, against M1


def test_the_baseline_and_the_daily_tables_equal_m1s_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    symbols = ("BTCUSDT", "ETHUSDT")
    perp = {s: bt.hourly(40 + i, 100.0 / (i + 1), bt.COUNT) for i, s in enumerate(symbols)}
    paths = bt.make_world(tmp_path / "world", perp, spot=True)
    monkeypatch.setattr(m1_atlas, "MIN_SEGMENT_BARS", 2)
    monkeypatch.delenv(m1_atlas.WORKERS_ENV, raising=False)
    config = {
        "include_holdout_a": True,
        "include_lockbox": True,
        "seed": 20261202,
        "datasets": [
            {"id": "p3c", "path": str(paths["research-p3c"]), "kind": "export"},
            *({"id": ds, "path": str(paths[ds]), "kind": "sums"} for ds in m1_atlas.PULL_IDS),
        ],
        "symbols": list(symbols),
        "timeframes": ["1d"],
        "draws": 100,
        "d3_draws_1h": 0,
        "nulls": ["joint-block-shuffle", "joint-sign-flip"],
        "perp_start": {s: bt.START_MS for s in symbols},
        "perp_start_source": "the synthetic fixture",
        "vol_split": False,
    }
    revision = tmp_path / "REVISION"
    revision.write_text(f"{COMMIT}\n", encoding="utf-8")
    record = runner.run_study(
        m1_atlas, "sandbox.studies.m1_atlas", config, tmp_path / "out", revision_file=revision, now=lambda: FIXED_NOW
    )
    records = pd.read_csv(record.run_dir / "records.csv")
    theirs_daily = pq.read_table(record.run_dir / "daily.parquet").to_pandas()
    theirs_daily = theirs_daily[(theirs_daily["recordId"] == "m1-baseline-1d") & (theirs_daily["era"] == "perp")]
    frames = {}
    for symbol in symbols:
        hour, day, export = bt.pulls_of(paths)
        frames[symbol] = t1_bars.load_coin_bars(day, export, symbol, "1d").frame
    costs = {symbol: m.cost_of(symbol) for symbol in symbols}

    mine = m.score_real(frames, "1d", costs, lines=[], baseline=True)["t1-baseline-1d"]

    row = records[(records["recordId"] == "m1-baseline-1d") & (records["era"] == "perp")].iloc[0]
    assert mine.figure == pytest.approx(float(row["observed"]), rel=1e-12, abs=1e-15)
    assert mine.extras["trades"] == float(row["trades"])
    assert mine.extras["openAtEnd"] == float(row["openAtEnd"])
    assert mine.extras["meanNetPerTrade"] == pytest.approx(float(row["meanNetPerTrade"]), rel=1e-12)
    for symbol in symbols:
        theirs = theirs_daily[theirs_daily["symbol"] == symbol]
        columns = ["day", "bars", "gross", "cost", "net", "longNet", "shortNet"]
        pd.testing.assert_frame_equal(
            mine.daily[symbol][columns],
            theirs[columns].reset_index(drop=True),
            check_exact=False,
            rtol=1e-12,
            atol=1e-15,
        )
    # The costs M1 gives the same coins are the costs of this module.
    context = runner.Context(
        config=config,
        study="x",
        commit=COMMIT,
        config_hash="0" * 64,
        datasets=(),
        paths={entry["id"]: Path(entry["path"]) for entry in config["datasets"]},
        include_holdout_a=True,
        include_lockbox=True,
        seed=1,
        run_dir=tmp_path,
    )
    settings = m1_atlas.parse_config(config)
    inputs = m1_atlas.draw_inputs(m1_atlas.load_market(context, settings), settings)
    assert inputs[("perp", "1d")].costs == costs


def test_the_baseline_funding_and_end_conventions_follow_m1() -> None:
    frames = panel(11, n=300, coins=2)
    costs = {symbol: m.cost_of(symbol) for symbol in frames}
    start = int(frames["BTCUSDT"]["openTime"].iloc[0])
    funding = {
        symbol: pd.DataFrame(
            {
                "time": start - 8 * HOUR + np.arange(300 // 8 + 3, dtype=np.int64) * 8 * HOUR + 1,
                "rate": 1e-4 * (1.0 + np.arange(300 // 8 + 3) % 4),
                "intervalHours": 8.0,
            }
        )
        for symbol in frames
    }

    mine = m.score_real(frames, "1h", costs, funding, lines=[])["t1-baseline-1h"]

    assert mine.kind == "control"
    assert list(mine.trades["BTCUSDT"].columns) == list(t1_cells.TRADE_COLUMNS)
    held = measures.rule_trades(
        measures.baseline_episodes(frames["BTCUSDT"]), frames["BTCUSDT"], HOUR, delay=0, mark_open_at_end=True
    )[0]
    theirs = measures.trade_funding(held, funding["BTCUSDT"])
    ours = measures.trade_funding(
        pd.DataFrame(
            {
                "sign": held["sign"],
                "entryTime": held["entryTime"],
                "exitTime": held["exitTime"],
            }
        ),
        funding["BTCUSDT"],
    )
    pd.testing.assert_frame_equal(theirs, ours)
    assert mine.extras["fundingCovered"] + mine.extras["fundingUncovered"] == mine.extras["trades"]
    # The last trade of each coin is the one marked open at the end.
    assert mine.extras["openAtEnd"] == 2.0
    assert set(mine.trades["BTCUSDT"]["exitKind"]) <= {"signal", "end"}
    assert (
        mine.trades["BTCUSDT"]["exitSignalIdx"][mine.trades["BTCUSDT"]["exitKind"] == "signal"]
        == (mine.trades["BTCUSDT"]["exitIdx"][mine.trades["BTCUSDT"]["exitKind"] == "signal"] - 1)
    ).all()


# 9. The daily table


def test_the_daily_table_sums_the_bars_of_each_utc_day() -> None:
    start = 1_577_836_800_000 + 5 * HOUR  # a series that starts at 05:00 so that the first day is short
    n = 60
    rng = np.random.default_rng(3)
    returns = pd.DataFrame(
        {
            "openTime": start + np.arange(n, dtype=np.int64) * HOUR,
            "gross": rng.normal(0, 0.01, n),
            "cost": np.abs(rng.normal(0, 0.001, n)),
            "longNet": rng.normal(0, 0.01, n),
            "shortNet": rng.normal(0, 0.01, n),
        }
    )

    table = m.daily_of(returns)

    expected: dict[int, list[int]] = {}
    for position, t in enumerate(returns["openTime"].tolist()):
        expected.setdefault(t // DAY * DAY, []).append(position)
    assert table["day"].tolist() == sorted(expected)
    for _, row in table.iterrows():
        rows = expected[int(row["day"])]
        assert row["bars"] == len(rows)
        for column in ("gross", "cost", "longNet", "shortNet"):
            assert row[column] == pytest.approx(sum(returns[column].iloc[r] for r in rows), rel=1e-12, abs=1e-15)
        assert row["net"] == pytest.approx(row["gross"] - row["cost"])
    assert int(table["bars"].iloc[0]) == 19  # 05:00 to 23:00
    assert table["bars"].dtype == np.int32


# 10. Preflight


def run_preflight_lines(config_path: Path) -> tuple[int, list[str]]:
    lines: list[str] = []
    code = m.run_preflight(str(config_path), lines.append)
    return code, lines


def test_the_preflight_prints_counts_and_the_hash_and_nothing_else(
    world: dict[str, Any], tmp_path: Path, small_floor: None
) -> None:
    config = config_of(world["paths"])
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")

    code, lines = run_preflight_lines(path)

    assert code == 0
    text = "\n".join(lines)
    digest = m.rebuild_declaration(runner.fingerprint(config["datasets"]))[1]
    assert lines[0] == f"declaration hash {digest}"
    assert lines[1] == "config declarationHash matches"
    assert lines[2:7] == ["cells 336", "trial_lines 672", "controls 3", "charged 675", "coins 10"]
    # No number with a decimal point: no price, no return, no figure of a line.
    assert re.search(r"\d\.\d", text) is None
    # No date from 2025-01-01 on.
    for year, month, day in re.findall(r"(\d{4})-(\d{2})-(\d{2})", text):
        assert (int(year), int(month), int(day)) < (2025, 1, 1)
    # No word that names a result.
    for word in ("figure", "net", "gross", "return", "price", "sharpe", "p-value"):
        assert word not in text.lower().replace("first_defined", "").replace("declaration", "")
    bars_lines = [line for line in lines if " bars " in line]
    assert len(bars_lines) == 30
    assert sum(1 for line in lines if "first_defined_bar" in line) == 30
    assert sum(1 for line in lines if "funding_rows" in line) == 10
    first = next(line for line in lines if line.startswith("BTCUSDT 1h bars"))
    assert "first_open 2024-11-18T00:00:00Z" in first
    assert "last_open 2024-12-31T23:00:00Z" in first
    assert "dropped_flat 0 missing_steps 0 missing_days 0" in first
    assert f"bars {bt.BEFORE_END} " in first


def test_the_preflight_counts_the_bars_the_engine_refuses_per_coin_and_timeframe(
    world: dict[str, Any], tmp_path: Path, small_floor: None
) -> None:
    clean = tmp_path / "clean.json"
    clean.write_text(json.dumps(config_of(world["paths"])), encoding="utf-8")
    _, clean_lines = run_preflight_lines(clean)
    paths = torn_world(tmp_path / "world")
    torn = tmp_path / "torn.json"
    torn.write_text(json.dumps(config_of(paths)), encoding="utf-8")

    code, lines = run_preflight_lines(torn)

    assert code == 0  # the preflight reports, only `plan` refuses
    assert all(" bad_bars 0 " in line for line in clean_lines if " bars " in line)
    first = next(line for line in lines if line.startswith(f"{m.SIGNAL_COINS[0]} 1h bars"))
    assert " bad_bars 2 " in first
    other = next(line for line in lines if line.startswith(f"{m.SIGNAL_COINS[1]} 1h bars"))
    assert " bad_bars 0 " in other
    assert len([line for line in lines if " bars " in line]) == 30


def test_the_preflight_prints_the_end_of_each_warm_up_as_a_bar_index(
    world: dict[str, Any], tmp_path: Path, small_floor: None
) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config_of(world["paths"])), encoding="utf-8")

    _, lines = run_preflight_lines(path)

    line = next(line for line in lines if line.startswith("BTCUSDT 1h first_defined_bar"))
    found = dict(item.split("=") for item in line.split()[3:])
    assert found == {
        "ma10-50": "49",
        "ma20-100": "99",
        "ma50-200": "199",
        "don20": "20",
        "don55": "55",
        "don100": "100",
        "tsm30": "30",
        "tsm90": "90",
        "zs20-2": "19",
        "zs20-3": "19",
        "zs50-2": "49",
        "zs50-3": "49",
        "rsi14-20": "19",
        "rsi14-30": "19",
    }
    daily = next(line for line in lines if line.startswith("BTCUSDT 1d first_defined_bar"))
    assert "ma50-200=none" in daily  # 44 daily bars never reach it


def test_the_preflight_exits_1_when_the_config_hash_differs_and_prints_everything_first(
    world: dict[str, Any], tmp_path: Path, small_floor: None
) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config_of(world["paths"], declaration_hash="0" * 64)), encoding="utf-8")

    code, lines = run_preflight_lines(path)

    assert code == 1
    assert "config declarationHash DIFFERS" in lines
    assert len(lines) > 60


def test_the_preflight_writer_refuses_a_date_of_the_sealed_span() -> None:
    seen: list[str] = []
    write = m.guarded_writer(seen.append)

    write("last_open 2024-12-31T23:00:00Z")
    for bad in ("2025-01-01T00:00:00Z", "first 2026-03-04", "x 2025-12-31"):
        with pytest.raises(RuntimeError, match="sealed span"):
            write(bad)

    assert seen == ["last_open 2024-12-31T23:00:00Z"]


def test_main_runs_the_preflight_only_and_exits_2_for_a_bad_config(
    world: dict[str, Any], tmp_path: Path, small_floor: None, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config_of(world["paths"])), encoding="utf-8")

    assert m.main(["--preflight", "--config", str(path)]) == 0
    printed = capsys.readouterr().out
    assert printed.startswith("declaration hash ")

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"seed": 1}), encoding="utf-8")
    assert m.main(["--preflight", "--config", str(bad)]) == 2
    assert "bad input" in capsys.readouterr().err
    assert m.main(["--preflight"]) == 2
    with pytest.raises(SystemExit) as raised:
        m.main([])
    assert raised.value.code == 2
